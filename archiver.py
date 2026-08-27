import os
import sys
import logging
import zipfile
import tarfile
import gzip
import bz2
import lzma
import shutil
import tempfile
import threading
import subprocess
from pathlib import Path
from io import BytesIO

logger = logging.getLogger(__name__)

from formats import ARCHIVE_FORMATS, FORMAT_BY_EXT
from deps import ensure_tool

try:
    import rarfile
    HAS_RARFILE = True
except ImportError:
    HAS_RARFILE = False

try:
    import patoolib
    HAS_PATOOL = True
except ImportError:
    HAS_PATOOL = False

try:
    import ncompress
    HAS_NCOMPRESS = True
except ImportError:
    HAS_NCOMPRESS = False

try:
    import pyunpack
    HAS_PYUNPACK = True
except ImportError:
    HAS_PYUNPACK = False


COMPRESSION_LEVELS = {
    'store':  0,
    'fastest': 1,
    'fast': 3,
    'normal': 5,
    'good': 7,
    'best': 9,
}

COMPRESSION_NAMES = {
    0: 'Store (no compression)',
    1: 'Fastest',
    2: 'Fast',
    3: 'Fast',
    4: 'Normal',
    5: 'Normal',
    6: 'Good',
    7: 'Good',
    8: 'Best',
    9: 'Best (maximum)',
}

ENCRYPTION_METHODS = ['zipcrypto', 'aes256']


UNITS = ['B', 'KB', 'MB', 'GB']
UNIT_MULTIPLIERS = {'B': 1.0 / (1024*1024), 'KB': 1.0 / 1024, 'MB': 1.0, 'GB': 1024.0}

def convert_to_mb(value, unit):
    return value * UNIT_MULTIPLIERS.get(unit, 1.0)

def convert_from_mb(mb_value, unit):
    if unit == 'B':
        return int(mb_value * 1024 * 1024)
    elif unit == 'KB':
        return int(mb_value * 1024)
    elif unit == 'GB':
        return mb_value / 1024.0
    return mb_value


class ArchiveOptions:
    def __init__(self):
        self.compression_level = 5
        self.compression_level_name = 'normal'
        self.password = None
        self.encryption_method = 'zipcrypto'
        self.encrypt_filenames = True
        self.solid = True
        self.split_volumes = False
        self.volume_size = 0
        self.volume_unit = 'MB'
        self.threads = 0
        self.overwrite = True
        self.recurse = True
        self.recovery_record = False
        self.recovery_record_pct = 5

    @property
    def volume_size_mb(self):
        return convert_to_mb(self.volume_size, self.volume_unit)

    @classmethod
    def from_dict(cls, d):
        opts = cls()
        if 'compression_level' in d:
            opts.compression_level = d['compression_level']
        if 'password' in d and d['password']:
            opts.password = d['password']
        if 'encryption_method' in d:
            opts.encryption_method = d['encryption_method']
        if 'encrypt_filenames' in d:
            opts.encrypt_filenames = d['encrypt_filenames']
        if 'solid' in d:
            opts.solid = d['solid']
        if 'split_volumes' in d:
            opts.split_volumes = d['split_volumes']
        if 'volume_size' in d:
            opts.volume_size = d['volume_size']
        if 'volume_unit' in d:
            opts.volume_unit = d['volume_unit']
        if 'threads' in d:
            opts.threads = d['threads']
        if 'overwrite' in d:
            opts.overwrite = d['overwrite']
        if 'recurse' in d:
            opts.recurse = d['recurse']
        if 'recovery_record' in d:
            opts.recovery_record = d['recovery_record']
        if 'recovery_record_pct' in d:
            opts.recovery_record_pct = d['recovery_record_pct']
        return opts


class ArchiveEntry:
    def __init__(self, name, size=0, compressed_size=0, modified=None, is_dir=False, crc=None, method=None):
        self.name = name
        self.size = size
        self.compressed_size = compressed_size
        self.modified = modified
        self.is_dir = is_dir
        self.crc = crc
        self.method = method

    @property
    def ratio(self):
        if self.size and self.compressed_size:
            return f"{100 * self.compressed_size / self.size:.1f}%"
        return "-"


class ArchiveBase:
    supports_multithreaded = False

    def __init__(self, path, mode='r', password=None):
        self.path = path
        self.mode = mode
        self.password = password
        self._handle = None
        self.comment = None

    def open(self):
        raise NotImplementedError

    def close(self):
        if self._handle:
            self._handle.close()

    def list_contents(self):
        raise NotImplementedError

    def extract(self, members=None, dest='.', progress_cb=None):
        raise NotImplementedError

    def test(self, progress_cb=None):
        raise NotImplementedError

    def repair(self, output_dir=None, progress_cb=None):
        raise NotImplementedError

    def get_comment(self):
        return self.comment

    def set_comment(self, text):
        self.comment = text

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *args):
        self.close()


class ZipArchive(ArchiveBase):
    supports_multithreaded = True

    def open(self):
        try:
            self._handle = zipfile.ZipFile(self.path, self.mode)
            if self.password:
                self._handle.setpassword(self.password.encode())
            self.comment = self._handle.comment.decode('utf-8', errors='replace') if self._handle.comment else ""
        except zipfile.BadZipFile:
            raise ValueError(f"Corrupt ZIP archive: {self.path}")

    def get_comment(self):
        if self._handle:
            return self._handle.comment.decode('utf-8', errors='replace') if self._handle.comment else ""
        return self.comment or ""

    def set_comment(self, text):
        self.comment = text
        if self._handle and self.mode in ('w', 'a'):
            self._handle.comment = text.encode('utf-8') if text else b''

    def list_contents(self):
        entries = []
        for info in self._handle.infolist():
            entries.append(ArchiveEntry(
                name=info.filename,
                size=info.file_size,
                compressed_size=info.compress_size,
                modified=info.date_time,
                is_dir=info.filename.endswith('/'),
                crc=info.CRC,
                method=info.compress_type
            ))
        return entries

    def extract(self, members=None, dest='.', progress_cb=None):
        names = members if members else [e.name for e in self.list_contents()]
        total = len(names)
        for i, name in enumerate(names):
            self._handle.extract(name, dest)
            if progress_cb:
                progress_cb(i + 1, total, f"Extracting: {name}")

    def test(self, progress_cb=None):
        entries = self.list_contents()
        total = len(entries)
        for i, entry in enumerate(entries):
            try:
                data = self._handle.read(entry.name)
            except Exception as e:
                raise ValueError(f"Corrupt: {entry.name}: {e}")
            if progress_cb:
                progress_cb(i + 1, total, f"Testing: {entry.name}")
        return True

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None, options=None, parallel=False):
        import zlib
        opts = options or ArchiveOptions()
        level = max(0, min(9, opts.compression_level))

        logger.info(f"ZipArchive.create: output={output_path}, total_files={len(files)}, level={level}")

        if shutil.which('7z') and level > 0:
            import tempfile
            tmpdir = tempfile.mkdtemp()
            try:
                total = len(files)
                if parallel:
                    from damm import parallel_stage_files
                    staging = parallel_stage_files(files, tmpdir, arcname_cb, progress_cb)
                else:
                    staging = []
                    for i, fpath in enumerate(files):
                        if not os.path.exists(fpath):
                            logger.warning(f"ZipArchive[7z]: file missing, skipping: {fpath!r}")
                            continue
                        arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                        dest = os.path.join(tmpdir, arcname)
                        try:
                            os.makedirs(os.path.dirname(dest), exist_ok=True)
                            if os.path.isdir(fpath):
                                shutil.copytree(fpath, dest, dirs_exist_ok=True)
                            else:
                                shutil.copy2(fpath, dest)
                        except FileNotFoundError:
                            logger.warning(f"ZipArchive[7z]: file deleted during staging, skipping: {fpath!r}")
                            continue
                        staging.append(dest)
                        if progress_cb:
                            progress_cb(len(staging), total, f"Staging: {arcname}")
                if not staging:
                    raise RuntimeError("No files to add to archive")
                _7z_args = ['7z', 'a', '-tzip', '-y', '-spf']
                _7z_args.append(f'-mx{level}')
                if opts.password:
                    _7z_args.append(f'-p{opts.password}')
                threads = f'-mmt{opts.threads}' if opts.threads > 0 else '-mmt=on'
                _7z_args.append(threads)
                _7z_args.append(output_path)
                rel_staging = [os.path.relpath(p, tmpdir) for p in staging]
                _7z_args.extend(rel_staging)
                _safe = [a if not a.startswith('-p') else a[:3] + '***' for a in _7z_args]
                logger.debug(f"7z zip cmd: {' '.join(_safe)}")
                proc = subprocess.Popen(_7z_args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, bufsize=1, cwd=tmpdir)
                compressed = 0
                for line in proc.stdout:
                    s = line.strip()
                    if s.startswith('Compressing '):
                        compressed += 1
                        if progress_cb:
                            progress_cb(compressed, len(staging), f"Compressing ({compressed}/{len(staging)})")
                proc.wait()
                if proc.returncode == 0:
                    logger.info(f"ZipArchive.create via 7z done: {len(staging)} files")
                    return
                logger.warning(f"7z zip create failed (rc={proc.returncode}), falling back to Python zipfile")
            except Exception as e:
                logger.warning(f"7z zip create error, falling back to Python zipfile: {e}")
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)

        compress_type = zipfile.ZIP_STORED if level == 0 else zipfile.ZIP_DEFLATED

        if level > 0:
            try:
                if hasattr(zipfile, 'ZIP_BZIP2'):
                    compress_type = zipfile.ZIP_BZIP2
                if hasattr(zipfile, 'ZIP_LZMA') and level >= 7:
                    compress_type = zipfile.ZIP_LZMA
            except Exception:
                pass

        with zipfile.ZipFile(output_path, 'w', compress_type) as zf:
            if opts.password:
                zf.setpassword(opts.password.encode() if isinstance(opts.password, str) else opts.password)

            total = len(files)
            added = 0
            skipped = 0
            for i, fpath in enumerate(files):
                if not os.path.exists(fpath):
                    logger.warning(f"ZipArchive: file missing before write, skipping: {fpath!r}")
                    skipped += 1
                    continue
                arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                zi = zipfile.ZipInfo(arcname)
                if opts.password:
                    zi.flag_bits |= 0x1
                try:
                    zf.write(fpath, arcname)
                    logger.debug(f"ZipArchive: wrote {fpath!r} -> {arcname!r}")
                except FileNotFoundError:
                    logger.warning(f"ZipArchive: file deleted during write, skipping: {fpath!r}")
                    skipped += 1
                    continue
                except Exception as e:
                    logger.error(f"ZipArchive: write error for {fpath!r}: {e}")
                    raise
                added += 1
                if progress_cb:
                    progress_cb(added, total, f"Adding: {arcname}")

            logger.info(f"ZipArchive.create done: added={added}, skipped={skipped}, total={total}")


class TarArchive(ArchiveBase):
    supports_multithreaded = True

    def __init__(self, path, mode='r', password=None, compression=None):
        super().__init__(path, mode, password)
        self.compression = compression or self._detect_compression()

    def _detect_compression(self):
        p = self.path.lower()
        if p.endswith(('.tar.gz', '.tgz')):
            return 'gz'
        if p.endswith(('.tar.bz2', '.tbz2', '.tbz')):
            return 'bz2'
        if p.endswith(('.tar.xz', '.txz')):
            return 'xz'
        if p.endswith('.tar.zst'):
            return 'zst'
        return ''

    def open(self):
        mode_map = {'r': 'r', 'w': 'w', 'a': 'a'}
        mode = mode_map.get(self.mode, 'r')
        if self.compression:
            mode += ':' + self.compression
        self._handle = tarfile.open(self.path, mode)

    def list_contents(self):
        entries = []
        for info in self._handle.getmembers():
            entries.append(ArchiveEntry(
                name=info.name,
                size=info.size,
                compressed_size=info.offset_data if hasattr(info, 'offset_data') else 0,
                modified=info.mtime,
                is_dir=info.isdir(),
            ))
        return entries

    def extract(self, members=None, dest='.', progress_cb=None):
        names = members if members else [e.name for e in self.list_contents()]
        total = len(names)
        for i, name in enumerate(names):
            self._handle.extract(name, dest)
            if progress_cb:
                progress_cb(i + 1, total, f"Extracting: {name}")

    def test(self, progress_cb=None):
        entries = self.list_contents()
        total = len(entries)
        for i, entry in enumerate(entries):
            f = self._handle.extractfile(entry.name)
            if f:
                while f.read(8192):
                    pass
                f.close()
            if progress_cb:
                progress_cb(i + 1, total, f"Testing: {entry.name}")
        return True

    @staticmethod
    def create(output_path, files, arcname_cb=None, compression='gz', progress_cb=None, options=None, parallel=False):
        opts = options or ArchiveOptions()
        logger.info(f"TarArchive.create: output={output_path}, files={len(files)}, compression={compression}")

        cli_tool = None
        cli_prog = None
        if compression == 'gz':
            cli_tool = shutil.which('pigz')
            cli_prog = 'pigz'
        elif compression == 'bz2':
            cli_tool = shutil.which('pbzip2')
            cli_prog = 'pbzip2'
        elif compression == 'xz':
            cli_tool = shutil.which('xz')
            threads = f'-T{opts.threads}' if opts.threads > 0 else '-T0'
            cli_prog = f'xz {threads}'
        if cli_tool:
            import tempfile
            tmpdir = tempfile.mkdtemp()
            try:
                total = len(files)
                staged_names = []
                if parallel:
                    from damm import parallel_stage_files
                    staged_list = parallel_stage_files(files, tmpdir, arcname_cb, progress_cb)
                    staged_names = [os.path.basename(p) for p in staged_list]
                    staged = len(staged_list)
                else:
                    staged = 0
                    for i, fpath in enumerate(files):
                        if not os.path.exists(fpath):
                            logger.warning(f"TarArchive: file missing, skipping: {fpath!r}")
                            continue
                        arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                        dest = os.path.join(tmpdir, arcname)
                        try:
                            os.makedirs(os.path.dirname(dest), exist_ok=True)
                            if os.path.isdir(fpath):
                                shutil.copytree(fpath, dest, dirs_exist_ok=True)
                            else:
                                shutil.copy2(fpath, dest)
                        except FileNotFoundError:
                            logger.warning(f"TarArchive: file deleted during staging, skipping: {fpath!r}")
                            continue
                        staged_names.append(arcname)
                        staged += 1
                        if progress_cb:
                            progress_cb(staged, total, f"Staging: {arcname}")
                if not staged:
                    raise RuntimeError("No files to add to archive")
                subprocess.run(
                    ['tar', '-c', '-I', cli_prog, '-f', output_path, '-C', tmpdir] + staged_names,
                    check=True, timeout=900,
                )
                logger.info(f"TarArchive.create via CLI done: {staged} files, tool={cli_tool}")
                return
            except Exception as e:
                logger.warning(f"TarArchive CLI create failed, falling back to Python: {e}")
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)

        mode = f'w:{compression}' if compression else 'w'
        with tarfile.open(output_path, mode) as tf:
            total = len(files)
            added = 0
            for i, fpath in enumerate(files):
                if not os.path.exists(fpath):
                    logger.warning(f"TarArchive: file missing, skipping: {fpath!r}")
                    continue
                arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                try:
                    tf.add(fpath, arcname, recursive=opts.recurse)
                    logger.debug(f"TarArchive: added {fpath!r} -> {arcname!r}")
                except FileNotFoundError:
                    logger.warning(f"TarArchive: file deleted during add, skipping: {fpath!r}")
                    continue
                added += 1
                if progress_cb:
                    progress_cb(added, total, f"Adding: {arcname}")
            logger.info(f"TarArchive.create done: added={added}, total={total}")


class RarArchive(ArchiveBase):
    def open(self):
        if not HAS_RARFILE:
            raise RuntimeError("rarfile module not installed")
        self._handle = rarfile.RarFile(self.path)
        if self.password:
            self._handle.setpassword(self.password)

    def list_contents(self):
        entries = []
        for info in self._handle.infolist():
            entries.append(ArchiveEntry(
                name=info.filename,
                size=info.file_size,
                compressed_size=info.compress_size,
                modified=info.date_time if hasattr(info, 'date_time') else None,
                is_dir=info.filename.endswith('/'),
                crc=info.CRC if hasattr(info, 'CRC') else None,
            ))
        return entries

    def extract(self, members=None, dest='.', progress_cb=None):
        names = members if members else [e.name for e in self.list_contents()]
        if not names:
            return
        if shutil.which('rar'):
            try:
                cmd = ['rar', 'x', '-y']
                if self.password:
                    cmd.append(f'-p{self.password}')
                cmd.append(self.path)
                cmd.extend(names)
                cmd.append(f'{dest}/')
                _safe = [a if not a.startswith('-p') else '-p***' for a in cmd]
                logger.debug(f"rar extract: {' '.join(_safe)}")
                total = len(names)
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       text=True, bufsize=1)
                extracted = 0
                for line in proc.stdout:
                    s = line.strip()
                    if 'Extracting' in s and 'OK' in s:
                        extracted += 1
                        if progress_cb:
                            progress_cb(extracted, total, f"Extracting ({extracted}/{total})")
                    logger.debug(f"rar_extract: {s}")
                proc.wait()
                if proc.returncode == 0 or proc.returncode == 10:
                    return
            except Exception as e:
                logger.warning(f"rar CLI extract failed, falling back to rarfile: {e}")
        total = len(names)
        for i, name in enumerate(names):
            self._handle.extract(name, dest)
            if progress_cb:
                progress_cb(i + 1, total, f"Extracting: {name}")

    def test(self, progress_cb=None):
        entries = self.list_contents()
        total = len(entries)
        for i, entry in enumerate(entries):
            data = self._handle.read(entry.name)
            if progress_cb:
                progress_cb(i + 1, total, f"Testing: {entry.name}")
        return True

    def repair(self, output_dir=None, progress_cb=None):
        if not shutil.which('rar'):
            ensure_tool('rar')
        if not shutil.which('rar'):
            raise RuntimeError("rar CLI not found. Install 'rar' from rarlab.com")
        out = output_dir or os.path.dirname(self.path)
        cmd = ['rar', 'r', '-y', self.path]
        if progress_cb:
            progress_cb(1, 1, "Repairing archive...")
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode not in (0, 10):
            raise RuntimeError(f"RAR repair failed (rc={result.returncode}): {result.stderr.strip()}")
        if progress_cb:
            progress_cb(1, 1, "Repair complete")

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None, options=None):
        import tempfile, shutil
        opts = options or ArchiveOptions()
        logger.info(f"RarArchive.create: output={output_path}, files={len(files)}")
        tmpdir = tempfile.mkdtemp()
        try:
            staging = []
            for i, fpath in enumerate(files):
                if not os.path.exists(fpath):
                    logger.warning(f"RarArchive: file missing, skipping: {fpath!r}")
                    continue
                arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                dest = os.path.join(tmpdir, arcname)
                try:
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    if os.path.isdir(fpath):
                        shutil.copytree(fpath, dest, dirs_exist_ok=True)
                    else:
                        shutil.copy2(fpath, dest)
                except FileNotFoundError:
                    logger.warning(f"RarArchive: file deleted during staging, skipping: {fpath!r}")
                    continue
                staging.append(dest)
                if progress_cb:
                    progress_cb(i + 1, len(files), f"Staging: {arcname}")
            logger.debug(f"RarArchive: staged {len(staging)} files in {tmpdir}")

            errors = []

            if not shutil.which('rar'):
                ensure_tool('rar')
            if not shutil.which('rar'):
                ensure_tool('rar')
            if shutil.which('rar'):
                try:
                    rar_args = ['rar', 'a', '-ep1', '-r']
                    level = max(0, min(5, opts.compression_level // 2))
                    rar_args.append(f'-m{level}')
                    if opts.password:
                        if opts.encrypt_filenames:
                            rar_args.append(f'-hp{opts.password}')
                        else:
                            rar_args.append(f'-p{opts.password}')
                    if opts.split_volumes and opts.volume_size_mb > 0:
                        rar_args.append(f'-v{opts.volume_size_mb}M')
                    if opts.recovery_record:
                        pct = max(1, min(100, opts.recovery_record_pct))
                        rar_args.append(f'-rr{pct}%')
                    rar_args.append(output_path)
                    rar_args.extend(staging)
                    _safe = [a if not a.startswith(('-hp', '-p')) else a[:3] + '***' for a in rar_args]
                    logger.debug(f"rar cmd: {' '.join(_safe)}")
                    proc = subprocess.Popen(rar_args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
                    total_files = len(staging)
                    compressed = 0
                    for line in proc.stdout:
                        s = line.strip()
                        if s.startswith('Adding') and 'OK' in s:
                            compressed += 1
                            if progress_cb:
                                progress_cb(compressed, total_files, f"Compressing ({compressed}/{total_files})")
                        logger.debug(f"rar: {s}")
                    proc.wait()
                    if proc.returncode == 0 or proc.returncode == 10:
                        return
                    errors.append(f"rar CLI failed (rc={proc.returncode})")
                except Exception as e:
                    errors.append(f"rar CLI error: {e}")

            if HAS_PATOOL:
                try:
                    import patoolib
                    patoolib.create_archive(output_path, staging)
                    return
                except Exception as e:
                    errors.append(f"patool: {e}")

            if shutil.which('7z'):
                try:
                    _7z_args = ['7z', 'a', '-tRAR', '-y']
                    level = max(0, min(5, opts.compression_level // 2))
                    _7z_args.append(f'-mx{level}')
                    if opts.password:
                        _7z_args.append(f'-p{opts.password}')
                        if opts.encrypt_filenames:
                            _7z_args.append('-mhe=on')
                    if opts.split_volumes and opts.volume_size_mb > 0:
                        _7z_args.append(f'-v{opts.volume_size_mb}M')
                    if opts.solid:
                        _7z_args.append('-ms=on')
                    _7z_args.append(output_path)
                    _7z_args.extend(staging)
                    _safe = [a if not a.startswith('-p') else a[:3] + '***' for a in _7z_args]
                    logger.debug(f"7z cmd: {' '.join(_safe)}")
                    proc = subprocess.Popen(_7z_args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
                    total_files = len(staging)
                    compressed = 0
                    for line in proc.stdout:
                        s = line.strip()
                        if s.startswith('Compressing '):
                            compressed += 1
                            if progress_cb:
                                progress_cb(compressed, total_files, f"Compressing ({compressed}/{total_files})")
                        logger.debug(f"7zrar: {s}")
                    proc.wait()
                    if proc.returncode == 0:
                        return
                    errors.append(f"7z RAR failed (rc={proc.returncode})")
                except Exception as e:
                    errors.append(f"7z error: {e}")

            raise RuntimeError(
                "Cannot create RAR archive. No working backend found.\n"
                "Install 'rar' CLI: sudo apt-get install rar\n"
                "Or download from: https://www.rarlab.com/download.htm\n"
                "Errors: " + "; ".join(errors)
            )
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


class SevenZipArchive(ArchiveBase):
    supports_multithreaded = True

    def open(self):
        if not HAS_PATOOL:
            raise RuntimeError("patool module not installed")

    def list_contents(self):
        return self._list_via_7z()

    def _list_via_7z(self):
        entries = []
        self._total_compressed_size = None
        try:
            cmd = ['7z', 'l', '-slt', self.path]
            if self.password:
                cmd.append(f'-p{self.password}')
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            archive_basename = os.path.basename(self.path)
            current = {}
            for line in result.stdout.split('\n'):
                line = line.strip()
                if line.startswith('Path = '):
                    current['name'] = line[7:]
                elif line.startswith('Size = '):
                    val = line[7:].strip()
                    current['size'] = int(val) if val else None
                elif line.startswith('Packed Size ='):
                    val = line[13:].strip()
                    current['compressed'] = int(val) if val else None
                elif not line and current:
                    name = current.get('name')
                    sz = current.get('size')
                    if name and sz is not None:
                        if name == archive_basename:
                            self._total_compressed_size = current.get('compressed', 0)
                        else:
                            entries.append(ArchiveEntry(
                                name=name,
                                size=sz,
                                compressed_size=current.get('compressed', 0),
                                is_dir=name.endswith('/'),
                            ))
                    current = {}
            if current:
                name = current.get('name')
                sz = current.get('size')
                if name and sz is not None:
                    if name == archive_basename:
                        self._total_compressed_size = current.get('compressed', 0)
                    else:
                        entries.append(ArchiveEntry(
                            name=name,
                            size=sz,
                            compressed_size=current.get('compressed', 0),
                            is_dir=name.endswith('/'),
                        ))
        except subprocess.TimeoutExpired:
            raise RuntimeError("7z listing timed out (60s). Archive may be corrupt.")
        except FileNotFoundError:
            raise RuntimeError("7z command not found. Install p7zip-full.")
        if self._total_compressed_size is None:
            try:
                cmd2 = ['7z', 'l', self.path]
                if self.password:
                    cmd2.append(f'-p{self.password}')
                result2 = subprocess.run(cmd2, capture_output=True, text=True, timeout=30)
                import re
                for line in result2.stdout.split('\n'):
                    line = line.strip()
                    if 'Total compressed size:' in line:
                        m = re.search(r'Total compressed size:\s*(\d+)', line)
                        if m:
                            self._total_compressed_size = int(m.group(1))
                            break
                    elif line and re.match(r'\s*\d+\s+\d+\s+\d+ files', line):
                        parts = line.split()
                        if len(parts) >= 3:
                            self._total_compressed_size = int(parts[1])
                            break
            except Exception:
                pass
        return entries

    def extract(self, members=None, dest='.', progress_cb=None):
        if HAS_PATOOL:
            import patoolib
            patoolib.extract_archive(self.path, outdir=dest)
            if progress_cb:
                progress_cb(1, 1, "Extraction complete")
        else:
            cmd = ['7z', 'x', self.path, f'-o{dest}', '-y']
            if self.password:
                cmd.append(f'-p{self.password}')
            subprocess.run(cmd, check=True)

    def test(self, progress_cb=None):
        if HAS_PATOOL:
            import patoolib
            patoolib.test_archive(self.path)
            if progress_cb:
                progress_cb(1, 1, "Test complete")
            return True
        else:
            result = subprocess.run(['7z', 't', self.path], capture_output=True, text=True)
            return result.returncode == 0

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None, options=None, parallel=False):
        opts = options or ArchiveOptions()
        import tempfile
        output_path = os.path.abspath(output_path)
        logger.info(f"SevenZipArchive.create: output={output_path}, files={len(files)}")
        tmpdir = tempfile.mkdtemp()
        try:
            if parallel:
                from damm import parallel_stage_files
                staging = parallel_stage_files(files, tmpdir, arcname_cb, progress_cb)
            else:
                staging = []
                for i, fpath in enumerate(files):
                    if not os.path.exists(fpath):
                        logger.warning(f"SevenZipArchive: file missing, skipping: {fpath!r}")
                        continue
                    arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                    dest = os.path.join(tmpdir, arcname)
                    try:
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        if os.path.isdir(fpath):
                            shutil.copytree(fpath, dest, dirs_exist_ok=True)
                        else:
                            shutil.copy2(fpath, dest)
                    except FileNotFoundError:
                        logger.warning(f"SevenZipArchive: file deleted during staging, skipping: {fpath!r}")
                        continue
                    staging.append(dest)
                    if progress_cb:
                        progress_cb(i + 1, len(files), f"Staging: {arcname}")
            if not staging:
                raise RuntimeError("No files to add to archive")
            logger.debug(f"SevenZipArchive: staged {len(staging)} files in {tmpdir}")

            errors = []

            if not shutil.which('7z'):
                ensure_tool('7z')
            if shutil.which('7z'):
                try:
                    _7z_args = ['7z', 'a', '-t7z', '-y', '-spf']
                    level = max(0, min(9, opts.compression_level))
                    _7z_args.append(f'-mx{level}')
                    if opts.password:
                        _7z_args.append(f'-p{opts.password}')
                        if opts.encrypt_filenames:
                            _7z_args.append('-mhe=on')
                        else:
                            _7z_args.append('-mhe=off')
                    if opts.solid:
                        _7z_args.append('-ms=on')
                    if opts.threads > 0:
                        _7z_args.append(f'-mmt{opts.threads}')
                    if opts.split_volumes and opts.volume_size_mb > 0:
                        _7z_args.append(f'-v{opts.volume_size_mb}M')
                    _7z_args.append(output_path)
                    rel_staging = [os.path.relpath(p, tmpdir) for p in staging]
                    _7z_args.extend(rel_staging)
                    _safe = [a if not a.startswith('-p') else a[:3] + '***' for a in _7z_args]
                    logger.debug(f"7z cmd: {' '.join(_safe)}")
                    proc = subprocess.Popen(_7z_args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, cwd=tmpdir)
                    total_files = len(staging)
                    compressed = 0
                    for line in proc.stdout:
                        s = line.strip()
                        if s.startswith('Compressing '):
                            compressed += 1
                            if progress_cb:
                                progress_cb(compressed, total_files, f"Compressing ({compressed}/{total_files})")
                        logger.debug(f"7z: {s}")
                    proc.wait()
                    if proc.returncode == 0:
                        return
                    errors.append(f"7z failed (rc={proc.returncode})")
                except Exception as e:
                    errors.append(f"7z error: {e}")

            if HAS_PATOOL:
                try:
                    import patoolib
                    patoolib.create_archive(output_path, staging)
                    return
                except Exception as e:
                    errors.append(f"patool: {e}")

            raise RuntimeError("Cannot create 7z archive. " + "; ".join(errors))
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


class ZooArchive(ArchiveBase):
    def open(self):
        if not shutil.which('zoo'):
            if not ensure_tool('zoo'):
                raise RuntimeError(
                    "The 'zoo' archiver is required for ZOO (.zoo) archives but "
                    "could not be installed automatically. Build it from source "
                    "(github.com/troglobit/zoo) or use the PyInstaller build of "
                    "Stuffed Beaver, which bundles it."
                )

    def list_contents(self):
        import datetime
        entries = []
        result = subprocess.run(
            ['zoo', 'l', self.path], capture_output=True, text=True, timeout=30,
        )
        lines = result.stdout.split('\n')
        parsing = False
        for line in lines:
            if line.startswith('--------'):
                parsing = not parsing
                continue
            if not parsing:
                continue
            tokens = line.split()
            if len(tokens) < 7:
                continue
            try:
                size = int(tokens[0])
                csize = int(tokens[2])
            except ValueError:
                continue
            method = tokens[1]
            name = ' '.join(tokens[7:])
            try:
                day = int(tokens[3])
                month_str = tokens[4]
                year_short = int(tokens[5])
                year = 2000 + year_short if year_short < 100 else year_short
                month_names = ['', 'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                               'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
                month = month_names.index(month_str) if month_str in month_names else 1
                time_parts = tokens[6].split(':')
                hour = int(time_parts[0])
                minute = int(time_parts[1])
                second = int(time_parts[2]) if len(time_parts) > 2 else 0
                modified = datetime.datetime(year, month, day, hour, minute, second)
            except (ValueError, IndexError):
                modified = None
            entries.append(ArchiveEntry(
                name=name,
                is_dir=name.endswith('/'),
                size=size,
                compressed_size=csize,
                modified=modified,
                method=method,
            ))
        return entries

    def extract(self, members=None, dest='.', progress_cb=None):
        os.makedirs(dest, exist_ok=True)
        if members:
            total = len(members)
            for i, m in enumerate(members):
                result = subprocess.run(
                    ['zoo', 'xO', self.path, m], capture_output=True, text=True,
                    cwd=dest, timeout=60,
                )
                if progress_cb:
                    progress_cb(i + 1, total, f"Extracting: {m}")
        else:
            subprocess.run(
                ['zoo', 'xO', self.path], capture_output=True, cwd=dest, timeout=120,
            )
            if progress_cb:
                progress_cb(1, 1, "Extraction complete")

    def test(self, progress_cb=None):
        result = subprocess.run(
            ['zoo', 't', self.path], capture_output=True, text=True, timeout=60,
        )
        ok = result.returncode == 0
        if progress_cb:
            progress_cb(1, 1, "Test OK" if ok else "Test FAILED")
        return ok

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None, options=None, parallel=False):
        import tempfile, shutil
        opts = options or ArchiveOptions()
        logger.info(f"ZooArchive.create: output={output_path}, files={len(files)}")
        tmpdir = tempfile.mkdtemp()
        try:
            if parallel:
                from damm import parallel_stage_files
                staging = parallel_stage_files(files, tmpdir, arcname_cb, progress_cb)
            else:
                staging = []
                total = len(files)
                for i, fpath in enumerate(files):
                    if not os.path.exists(fpath):
                        logger.warning(f"ZooArchive: file missing, skipping: {fpath!r}")
                        continue
                    arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                    dest = os.path.join(tmpdir, arcname)
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    if os.path.isdir(fpath):
                        shutil.copytree(fpath, dest, dirs_exist_ok=True)
                    else:
                        shutil.copy2(fpath, dest)
                    staging.append(dest)
                    if progress_cb:
                        progress_cb(i + 1, total, f"Staging: {arcname}")
            if not staging:
                raise RuntimeError("No files to add to archive")
            rel_paths = [os.path.relpath(p, tmpdir) for p in staging]
            result = subprocess.run(
                ['zoo', 'a', output_path] + rel_paths,
                capture_output=True, text=True, timeout=120,
                cwd=tmpdir,
            )
            if result.returncode != 0:
                raise RuntimeError(f"zoo create failed: {result.stderr.strip()}")
            logger.info(f"ZooArchive.create done: {len(staging)} files")
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


class PatoolArchive(ArchiveBase):
    def open(self):
        if not HAS_PATOOL:
            raise RuntimeError("patool module not installed")
        import patoolib

    def list_contents(self):
        import patoolib
        try:
            info = patoolib.get_archive_info(self.path)
            entries = []
            for name in info.get('files', []):
                entries.append(ArchiveEntry(name=name, is_dir=name.endswith('/')))
            return entries
        except Exception:
            return [ArchiveEntry(name=os.path.basename(self.path), size=os.path.getsize(self.path))]

    def extract(self, members=None, dest='.', progress_cb=None):
        import patoolib
        if members:
            for i, m in enumerate(members):
                patoolib.extract_archive(self.path, outdir=dest, verbosity=-1)
                if progress_cb:
                    progress_cb(i + 1, len(members), f"Extracting: {m}")
        else:
            patoolib.extract_archive(self.path, outdir=dest)
            if progress_cb:
                progress_cb(1, 1, "Extraction complete")

    def test(self, progress_cb=None):
        import patoolib
        patoolib.test_archive(self.path)
        if progress_cb:
            progress_cb(1, 1, "Test complete")
        return True

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None):
        import patoolib
        patoolib.create_archive(output_path, files)


_COMPRESS_EXT = {
    '.gz': (3, gzip.decompress, gzip.compress),
    '.bz2': (4, bz2.decompress, bz2.compress),
    '.xz': (3, lzma.decompress, lzma.compress),
    '.lzma': (3, lzma.decompress, lzma.compress),
    '.dz': (3, gzip.decompress, gzip.compress),
}

def _is_tar_data(data):
    return len(data) > 262 and data[257:262] == b'ustar'

def _extract_tar_or_file(decompressed, dest, out_name, members=None, progress_cb=None):
    if _is_tar_data(decompressed):
        import io
        with tarfile.open(fileobj=io.BytesIO(decompressed), mode='r:') as tf:
            names = members or [m.name for m in tf.getmembers()]
            total = len(names)
            for i, name in enumerate(names):
                try:
                    tf.extract(name, dest)
                except KeyError:
                    continue
                if progress_cb:
                    progress_cb(i + 1, total, f"Extracting: {name}")
    else:
        out_path = os.path.join(dest, out_name)
        with open(out_path, 'wb') as f_out:
            f_out.write(decompressed)
        if progress_cb:
            progress_cb(1, 1, f"Decompressed to: {out_name}")

def _list_tar_or_file(decompressed, fallback_name):
    if _is_tar_data(decompressed):
        import io
        entries = []
        with tarfile.open(fileobj=io.BytesIO(decompressed), mode='r:') as tf:
            for info in tf.getmembers():
                entries.append(ArchiveEntry(
                    name=info.name, size=info.size, is_dir=info.isdir(), modified=info.mtime,
                ))
        return entries
    return [ArchiveEntry(name=fallback_name, size=len(decompressed), compressed_size=len(decompressed))]


class GzipOnlyArchive(ArchiveBase):
    def open(self):
        pass

    def _get_info(self):
        ext = os.path.splitext(self.path)[1].lower()
        info = _COMPRESS_EXT.get(ext)
        if not info:
            raise ValueError(f"Unknown compression: {ext}")
        strip_len = info[0]
        out_name = os.path.basename(self.path)
        if out_name.lower().endswith(ext):
            out_name = out_name[:-strip_len]
        return ext, out_name, info

    def _read_decompress(self, progress_cb=None):
        if progress_cb:
            progress_cb(1, 3, "Reading archive...")
        with open(self.path, 'rb') as f:
            data = f.read()
        _ext, out_name, info = self._get_info()
        if progress_cb:
            progress_cb(2, 3, "Decompressing...")
        decompressed = _COMPRESS_EXT[_ext][1](data)
        if progress_cb:
            progress_cb(3, 3, "Decompressed")
        return decompressed, out_name

    def list_contents(self):
        data, name = self._read_decompress()
        return _list_tar_or_file(data, name)

    def extract(self, members=None, dest='.', progress_cb=None):
        data, out_name = self._read_decompress(progress_cb)
        os.makedirs(dest, exist_ok=True)
        if progress_cb:
            progress_cb(1, 1, "Writing...")
        _extract_tar_or_file(data, dest, out_name, members, progress_cb)

    def test(self, progress_cb=None):
        try:
            self._read_decompress()
        except Exception:
            return False
        if progress_cb:
            progress_cb(1, 1, "Test OK")
        return True

    @staticmethod
    def create_single(output_path, files, arcname_cb=None, progress_cb=None, options=None):
        ext = os.path.splitext(output_path)[1].lower()
        if ext not in _COMPRESS_EXT:
            raise ValueError(f"Cannot create {ext} archive")
        compress_func = _COMPRESS_EXT[ext][2]
        if len(files) == 1:
            if progress_cb:
                progress_cb(1, 4, "Reading input...")
            with open(files[0], 'rb') as f:
                data = f.read()
            if progress_cb:
                progress_cb(2, 4, "Compressing...")
            compressed = compress_func(data)
            if progress_cb:
                progress_cb(3, 4, "Writing...")
            with open(output_path, 'wb') as f_out:
                f_out.write(compressed)
        else:
            import io as _io
            buf = _io.BytesIO()
            total = len(files)
            with tarfile.open(fileobj=buf, mode='w') as tf:
                for i, fpath in enumerate(files):
                    arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                    tf.add(fpath, arcname, recursive=True)
                    if progress_cb:
                        progress_cb(i + 1, total, f"Adding: {arcname}")
            data = buf.getvalue()
            if progress_cb:
                total_tasks = total + 2
                progress_cb(total + 1, total_tasks, "Compressing...")
            compressed = compress_func(data)
            if progress_cb:
                progress_cb(total + 2, total_tasks, "Writing...")
            with open(output_path, 'wb') as f_out:
                f_out.write(compressed)
        if progress_cb:
            progress_cb(1, 1, "Compressed")


class CompressArchive(ArchiveBase):
    def open(self):
        pass

    def _strip_z(self, name):
        if name.lower().endswith('.z'):
            return name[:-2]
        return name

    def _decompress(self, progress_cb=None):
        if progress_cb:
            progress_cb(1, 3, "Reading archive...")
        with open(self.path, 'rb') as f:
            data = f.read()
        if progress_cb:
            progress_cb(2, 3, "Decompressing...")
        if HAS_NCOMPRESS:
            result = ncompress.decompress(data)
        else:
            result = subprocess.run(['compress', '-d', '-f', self.path, '-c'],
                                   capture_output=True)
            if result.returncode != 0:
                raise RuntimeError("compress decompression failed. Install: pip install ncompress")
            result = result.stdout
        if progress_cb:
            progress_cb(3, 3, "Decompressed")
        return result

    def list_contents(self):
        data = self._decompress()
        name = self._strip_z(os.path.basename(self.path))
        return _list_tar_or_file(data, name)

    def extract(self, members=None, dest='.', progress_cb=None):
        data = self._decompress(progress_cb)
        os.makedirs(dest, exist_ok=True)
        out_name = self._strip_z(os.path.basename(self.path))
        if progress_cb:
            progress_cb(1, 1, "Writing...")
        _extract_tar_or_file(data, dest, out_name, members, progress_cb)

    def test(self, progress_cb=None):
        try:
            self._decompress()
        except Exception:
            return False
        if progress_cb:
            progress_cb(1, 1, "Test OK")
        return True

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None, options=None):
        if not files:
            raise ValueError("No files to compress")
        data = None
        if len(files) == 1:
            if progress_cb:
                progress_cb(1, 3, "Reading input...")
            fpath = files[0]
            with open(fpath, 'rb') as f:
                data = f.read()
        else:
            total = len(files)
            tmp_tar = tempfile.mktemp(suffix='.tar')
            try:
                with tarfile.open(tmp_tar, 'w') as tf:
                    for i, fpath in enumerate(files):
                        arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                        tf.add(fpath, arcname, recursive=True)
                        if progress_cb:
                            progress_cb(i + 1, total, f"Adding: {arcname}")
                with open(tmp_tar, 'rb') as f:
                    data = f.read()
            finally:
                os.unlink(tmp_tar)

        if progress_cb:
            progress_cb(2, 3, "Compressing...")

        if HAS_NCOMPRESS:
            compressed = ncompress.compress(data)
            if progress_cb:
                progress_cb(3, 3, "Writing...")
            with open(output_path, 'wb') as f_out:
                f_out.write(compressed)
        elif shutil.which('compress') or (ensure_tool('compress') and shutil.which('compress')):
            if progress_cb:
                progress_cb(3, 3, "Writing...")
            tmp_in = tempfile.mktemp()
            try:
                with open(tmp_in, 'wb') as f:
                    f.write(data)
                result = subprocess.run(['compress', '-f', tmp_in],
                                       capture_output=True, text=True)
                compressed_path = tmp_in + '.Z'
                if os.path.exists(compressed_path):
                    shutil.move(compressed_path, output_path)
                if result.returncode != 0:
                    raise RuntimeError(f"compress failed: {result.stderr.strip()}")
            finally:
                for p in [tmp_in, tmp_in + '.Z']:
                    if os.path.exists(p):
                        os.unlink(p)
        else:
            raise RuntimeError(
                "Cannot create .Z archive. Install: pip install ncompress"
            )


class CpioArchive(ArchiveBase):
    def open(self):
        pass

    def list_contents(self):
        try:
            return self._list_via_parse()
        except Exception as e:
            logger.warning(f"cpio binary parse failed: {e}, falling back to cpio -it")
        if not shutil.which('cpio'):
            ensure_tool('cpio')
        if not shutil.which('cpio'):
            logger.warning("cpio binary not found, cannot list CPIO archive contents")
            return [ArchiveEntry(name=os.path.basename(self.path), size=os.path.getsize(self.path))]
        try:
            result = subprocess.run(
                ['cpio', '-it'],
                input=open(self.path, 'rb').read(),
                capture_output=True, timeout=30,
            )
            if result.returncode != 0:
                raise RuntimeError(f"cpio list failed: {result.stderr.decode().strip()}")
            entries = []
            for line in result.stdout.decode().split('\n'):
                name = line.strip()
                if not name or name == '.':
                    continue
                entries.append(ArchiveEntry(
                    name=name,
                    is_dir=name.endswith('/'),
                ))
            return entries
        except Exception as e:
            logger.warning(f"cpio list failed: {e}, returning archive-name-only fallback")
            return [ArchiveEntry(name=os.path.basename(self.path), size=os.path.getsize(self.path))]

    def _list_via_parse(self):
        entries = []
        with open(self.path, 'rb') as f:
            data = f.read()
        offset = 0
        while offset + 6 <= len(data):
            magic = data[offset:offset+6].decode('ascii', errors='replace')
            if magic == '070701' or magic == '070702':
                if offset + 110 > len(data):
                    break
                is_crc = (magic == '070702')
                mode = int(data[offset+14:offset+22], 16)
                mtime = int(data[offset+46:offset+54], 16)
                filesize = int(data[offset+54:offset+62], 16)
                namesize = int(data[offset+94:offset+102], 16)
                check = int(data[offset+102:offset+110], 16)
                name_raw = data[offset+110:offset+110+namesize-1]
                name = name_raw.decode('utf-8', errors='replace')
                if name == 'TRAILER!!!':
                    break
                if name and name != '.':
                    entries.append(ArchiveEntry(
                        name=name,
                        size=filesize,
                        compressed_size=filesize,
                        modified=mtime,
                        is_dir=bool(mode & 0o040000),
                        crc=check if is_crc else None,
                        method="Stored",
                    ))
                pad = (4 - (110 + namesize) % 4) % 4
                offset = offset + 110 + namesize + pad + filesize
                offset += (4 - filesize % 4) % 4
            elif magic == '070707':
                if offset + 76 > len(data):
                    break
                mode = int(data[offset+18:offset+24], 8)
                mtime = int(data[offset+48:offset+59], 8)
                namesize = int(data[offset+59:offset+65], 8)
                filesize = int(data[offset+65:offset+76], 8)
                name_raw = data[offset+76:offset+76+namesize-1]
                name = name_raw.decode('utf-8', errors='replace')
                if name == 'TRAILER!!!':
                    break
                if name and name != '.':
                    entries.append(ArchiveEntry(
                        name=name,
                        size=filesize,
                        compressed_size=filesize,
                        modified=mtime,
                        is_dir=bool(mode & 0o040000),
                        crc=None,
                        method="Stored",
                    ))
                pad = (2 - (76 + namesize) % 2) % 2
                offset = offset + 76 + namesize + pad + filesize
                offset += (2 - filesize % 2) % 2
            else:
                raise ValueError(f"Unknown CPIO magic at offset {offset}: {magic!r}")
        return entries

    def extract(self, members=None, dest='.', progress_cb=None):
        os.makedirs(dest, exist_ok=True)
        with open(self.path, 'rb') as f:
            data = f.read()
        if members:
            total = len(members)
            for i, member in enumerate(members):
                result = subprocess.run(
                    ['cpio', '-id', '--quiet', member],
                    input=data, capture_output=True, cwd=dest, timeout=30,
                )
                if result.returncode != 0:
                    raise RuntimeError(f"cpio extract failed for {member}: {result.stderr.decode()}")
                if progress_cb:
                    progress_cb(i + 1, total, f"Extracting: {member}")
        else:
            total = len(self.list_contents()) if progress_cb else 0
            proc = subprocess.Popen(
                ['cpio', '-idv'],
                stdin=subprocess.PIPE, cwd=dest, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            import threading as _t
            import re as _re
            _block_re = _re.compile(r'^\d+\s+blocks?$')
            extracted = 0
            def _reader():
                nonlocal extracted
                for raw in iter(proc.stdout.readline, b''):
                    name = raw.decode(errors='replace').strip()
                    if name and not name.startswith('cpio:') and not _block_re.match(name) and name != '.':
                        extracted += 1
                        if progress_cb:
                            progress_cb(min(extracted, total), total, f"Extracting: {name}")
            reader = _t.Thread(target=_reader, daemon=True)
            reader.start()
            proc.stdin.write(data)
            proc.stdin.close()
            proc.wait()
            reader.join()
            if proc.returncode != 0:
                raise RuntimeError(f"cpio extract failed (rc={proc.returncode})")
            if progress_cb:
                progress_cb(total, total, "Extraction complete")

    def test(self, progress_cb=None):
        try:
            subprocess.run(
                ['cpio', '-it'],
                input=open(self.path, 'rb').read(),
                capture_output=True, timeout=30, check=True,
            )
        except Exception:
            return False
        if progress_cb:
            progress_cb(1, 1, "Test OK")
        return True


class LzipArchive(ArchiveBase):
    def open(self):
        if not shutil.which('lzip'):
            ensure_tool('lzip')

    @staticmethod
    def _lzip_decompress(data):
        result = subprocess.run(['lzip', '-d', '-c'], input=data, capture_output=True, timeout=60)
        if result.returncode != 0:
            raise RuntimeError(f"lzip decompress failed: {result.stderr.decode()}")
        return result.stdout

    @staticmethod
    def _lzip_compress(data):
        result = subprocess.run(['lzip', '-c'], input=data, capture_output=True, timeout=900)
        if result.returncode != 0:
            raise RuntimeError(f"lzip compress failed: {result.stderr.decode()}")
        return result.stdout

    def list_contents(self):
        with open(self.path, 'rb') as f:
            data = f.read()
        decompressed = self._lzip_decompress(data)
        out_name = os.path.basename(self.path)
        if out_name.lower().endswith('.lz'):
            out_name = out_name[:-3]
        return _list_tar_or_file(decompressed, out_name)

    def extract(self, members=None, dest='.', progress_cb=None):
        if progress_cb:
            progress_cb(1, 3, "Reading archive...")
        with open(self.path, 'rb') as f:
            data = f.read()
        if progress_cb:
            progress_cb(2, 3, "Decompressing...")
        decompressed = self._lzip_decompress(data)
        os.makedirs(dest, exist_ok=True)
        out_name = os.path.basename(self.path)
        if out_name.lower().endswith('.lz'):
            out_name = out_name[:-3]
        if progress_cb:
            progress_cb(3, 3, "Writing...")
        _extract_tar_or_file(decompressed, dest, out_name, members, progress_cb)

    def test(self, progress_cb=None):
        try:
            self._lzip_decompress(open(self.path, 'rb').read())
        except Exception:
            return False
        if progress_cb:
            progress_cb(1, 1, "Test OK")
        return True

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None, options=None):
        if not files:
            raise ValueError("No files to compress")
        if len(files) == 1:
            if progress_cb:
                progress_cb(1, 3, "Reading input...")
            fpath = files[0]
            with open(fpath, 'rb') as f_in, open(output_path, 'wb') as f_out:
                if progress_cb:
                    progress_cb(2, 3, "Compressing...")
                subprocess.run(['lzip', '-c'], stdin=f_in, stdout=f_out, check=True, timeout=900)
        else:
            total = len(files)
            tmp_tar = tempfile.mktemp(suffix='.tar')
            try:
                with tarfile.open(tmp_tar, 'w') as tf:
                    for i, fpath in enumerate(files):
                        arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                        tf.add(fpath, arcname, recursive=True)
                        if progress_cb:
                            progress_cb(i + 1, total, f"Adding: {arcname}")
                with open(tmp_tar, 'rb') as f_in, open(output_path, 'wb') as f_out:
                    if progress_cb:
                        progress_cb(total + 1, total + 2, "Compressing...")
                    subprocess.run(['lzip', '-c'], stdin=f_in, stdout=f_out, check=True, timeout=900)
            finally:
                os.unlink(tmp_tar)
        if progress_cb:
            progress_cb(1, 1, "Compressed")


class ArjArchive(ArchiveBase):
    def open(self):
        if not shutil.which('arj'):
            ensure_tool('arj')

    def _get_orig_col(self, header):
        idx = header.find('Original')
        if idx < 0:
            idx = header.find('Compressed')
            if idx < 0:
                idx = 14
        return idx

    def list_contents(self):
        entries = []
        result = subprocess.run(
            ['arj', 'l', self.path], capture_output=True, text=True, timeout=30,
        )
        if result.returncode not in (0, 1):
            raise RuntimeError(f"arj list failed: {result.stderr.strip()}")
        lines = result.stdout.split('\n')
        orig_col = 14
        parsing = False
        for line in lines:
            if 'Original' in line and not parsing:
                orig_col = self._get_orig_col(line)
            if line.startswith('------'):
                parsing = not parsing
                continue
            if not parsing:
                continue
            name = line[:orig_col].strip()
            if not name or name == '------------' or name.startswith('---'):
                continue
            entries.append(ArchiveEntry(
                name=name,
                is_dir=name.endswith('/'),
                size=0,
            ))
        return entries

    def extract(self, members=None, dest='.', progress_cb=None):
        os.makedirs(dest, exist_ok=True)
        if members:
            total = len(members)
            for i, m in enumerate(members):
                result = subprocess.run(
                    ['arj', 'e', self.path, m, '-y'], capture_output=True, text=True,
                    cwd=dest, timeout=60,
                )
                if result.returncode not in (0, 1):
                    raise RuntimeError(f"arj extract failed for {m}: {result.stderr.strip()}")
                if progress_cb:
                    progress_cb(i + 1, total, f"Extracting: {m}")
        else:
            subprocess.run(
                ['arj', 'e', self.path, '-y'], capture_output=True, cwd=dest, timeout=120,
            )
            if progress_cb:
                progress_cb(1, 1, "Extraction complete")

    def test(self, progress_cb=None):
        result = subprocess.run(
            ['arj', 't', self.path], capture_output=True, text=True, timeout=60,
        )
        ok = result.returncode in (0, 1)
        if progress_cb:
            progress_cb(1, 1, "Test OK" if ok else "Test FAILED")
        return ok


class TarZstArchive(ArchiveBase):
    supports_multithreaded = True

    def open(self):
        pass

    def list_contents(self):
        entries = []
        result = subprocess.run(
            ['tar', '--zstd', '-tf', self.path],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            raise RuntimeError(f"tar --zstd list failed: {result.stderr.strip()}")
        for line in result.stdout.split('\n'):
            name = line.strip().lstrip('./')
            if not name:
                continue
            entries.append(ArchiveEntry(
                name=name,
                is_dir=name.endswith('/'),
                size=0,
            ))
        return entries

    def extract(self, members=None, dest='.', progress_cb=None):
        os.makedirs(dest, exist_ok=True)
        if members:
            total = len(members)
            for i, m in enumerate(members):
                subprocess.run(
                    ['tar', '--zstd', '-xf', self.path, '-C', dest, m],
                    check=True, timeout=900,
                )
                if progress_cb:
                    progress_cb(i + 1, total, f"Extracting: {m}")
        else:
            subprocess.run(
                ['tar', '--zstd', '-xf', self.path, '-C', dest],
                check=True, timeout=900,
            )
            if progress_cb:
                progress_cb(1, 1, "Extraction complete")

    def test(self, progress_cb=None):
        try:
            result = subprocess.run(
                ['tar', '--zstd', '-tf', self.path],
                capture_output=True, text=True, timeout=60,
            )
            ok = result.returncode == 0
        except Exception:
            ok = False
        if progress_cb:
            progress_cb(1, 1, "Test OK" if ok else "Test FAILED")
        return ok

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None, options=None, parallel=False):
        import tempfile, shutil
        opts = options or ArchiveOptions()
        logger.info(f"TarZstArchive.create: output={output_path}, files={len(files)}")
        tmpdir = tempfile.mkdtemp()
        try:
            if parallel:
                from damm import parallel_stage_files
                staging = parallel_stage_files(files, tmpdir, arcname_cb, progress_cb)
            else:
                staging = []
                for i, fpath in enumerate(files):
                    if not os.path.exists(fpath):
                        logger.warning(f"TarZstArchive: file missing, skipping: {fpath!r}")
                        continue
                    arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                    dest = os.path.join(tmpdir, arcname)
                    try:
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        if os.path.isdir(fpath):
                            shutil.copytree(fpath, dest, dirs_exist_ok=True)
                        else:
                            shutil.copy2(fpath, dest)
                    except FileNotFoundError:
                        logger.warning(f"TarZstArchive: file deleted during staging, skipping: {fpath!r}")
                        continue
                    staging.append(dest)
                    if progress_cb:
                        progress_cb(i + 1, len(files), f"Staging: {arcname}")
            if not staging:
                raise RuntimeError("No files to add to archive")
            zstd_threads = f'-T{opts.threads}' if opts.threads > 0 else '-T0'
            subprocess.run(
                ['tar', '-I', f'zstd {zstd_threads}', '-cf', output_path, '-C', tmpdir, '.'],
                check=True, timeout=900,
            )
            logger.info(f"TarZstArchive.create done: {len(staging)} files")
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        if progress_cb:
            progress_cb(1, 1, "Compressed")


def _parse_ar_members(data):
    """Parse a Unix ar (common) archive into {name: bytes} using pure Python.

    Used on platforms where the GNU `ar` binary is not available (e.g. Windows),
    so .deb archives can still be read. Handles plain member names, the GNU
    string table ('//' / '/<index>') and BSD '#1/<len>' style names.
    """
    members = {}
    if data[:8] != b'!<arch>\n':
        raise ValueError("Not a valid ar archive")
    pos = 8
    string_table = b''
    while pos + 60 <= len(data):
        header = data[pos:pos + 60]
        pos += 60
        if header[58:60] != b'`\n':
            break
        name_field = header[0:16].decode('ascii', errors='replace').rstrip()
        try:
            size = int(header[48:58].decode('ascii', errors='replace').strip())
        except ValueError:
            break
        if pos + size > len(data):
            break
        body = data[pos:pos + size]
        pos += size + (size % 2)
        if name_field in ('/', '//'):
            if name_field == '//':
                string_table = body
            continue
        name = name_field
        if name.startswith('//'):
            try:
                idx = int(name[2:])
            except ValueError:
                continue
            end_nl = string_table.find(b'\n', idx)
            if end_nl == -1:
                end_nl = len(string_table)
            name = string_table[idx:end_nl].decode('utf-8', errors='replace')
        elif name.startswith('#1/'):
            try:
                name_len = int(name[3:])
            except ValueError:
                continue
            name = body[:name_len].decode('utf-8', errors='replace')
            body = body[name_len:]
        members[name.rstrip('/')] = body
    return members


class DebArchive(ArchiveBase):
    def open(self):
        pass

    def _get_member_names(self):
        if shutil.which('ar'):
            result = subprocess.run(['ar', 't', self.path], capture_output=True, text=True, timeout=15)
            if result.returncode != 0:
                raise RuntimeError(f"Failed to list .deb members: {result.stderr.strip()}")
            return result.stdout.split()
        with open(self.path, 'rb') as f:
            return list(_parse_ar_members(f.read()).keys())

    def _extract_member_data(self, member_name):
        if shutil.which('ar'):
            result = subprocess.run(
                ['ar', 'p', self.path, member_name],
                capture_output=True, timeout=30,
            )
            if result.returncode != 0:
                raise RuntimeError(f"Failed to extract {member_name} from .deb")
            return result.stdout
        with open(self.path, 'rb') as f:
            members = _parse_ar_members(f.read())
        if member_name not in members:
            raise RuntimeError(f"Member {member_name} not found in .deb")
        return members[member_name]

    def _get_data_member(self):
        for name in self._get_member_names():
            if name.startswith('data.tar.'):
                return name
        return None

    def _get_control_member(self):
        for name in self._get_member_names():
            if name.startswith('control.tar.'):
                return name
        return None

    @staticmethod
    def _open_tar_data(data):
        import tarfile, io
        try:
            return tarfile.open(fileobj=io.BytesIO(data))
        except tarfile.ReadError:
            pass
        try:
            proc = subprocess.run(['zstd', '-dc'], input=data, capture_output=True, timeout=60)
            if proc.returncode == 0:
                return tarfile.open(fileobj=io.BytesIO(proc.stdout))
        except Exception:
            pass
        raise tarfile.ReadError("Cannot open tar data (tried native and zstd)")

    def _extract_member_tar(self, member_name, dest):
        data = self._extract_member_data(member_name)
        with self._open_tar_data(data) as tf:
            tf.extractall(path=dest)

    def _list_via_dpkg(self):
        if not shutil.which('dpkg-deb'):
            return None
        result = subprocess.run(
            ['dpkg-deb', '--contents', self.path],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            return None
        entries = []
        for line in result.stdout.split('\n'):
            line = line.strip()
            if not line:
                continue
            parts = line.split()
            if len(parts) < 6:
                continue
            perms = parts[0]
            name = parts[-1] if parts[-1] != '.' else ''
            if not name:
                continue
            name = name.lstrip('./')
            is_dir = perms.startswith('d')
            size_str = parts[4] if len(parts) > 4 else '0'
            try:
                size = int(size_str) if size_str.isdigit() else 0
            except (ValueError, IndexError):
                size = 0
            entries.append(ArchiveEntry(
                name=name, size=size, is_dir=is_dir,
            ))
        return entries if entries else None

    def _list_via_ar(self):
        data_member = self._get_data_member()
        if not data_member:
            return [ArchiveEntry(name=os.path.basename(self.path), size=os.path.getsize(self.path))]
        result = subprocess.run(
            ['ar', 'p', self.path, data_member],
            capture_output=True, timeout=30,
        )
        if result.returncode != 0:
            return [ArchiveEntry(name=os.path.basename(self.path), size=os.path.getsize(self.path))]
        try:
            entries = []
            with self._open_tar_data(result.stdout) as tf:
                for info in tf.getmembers():
                    entries.append(ArchiveEntry(
                        name=info.name, size=info.size, is_dir=info.isdir(),
                        modified=info.mtime,
                    ))
            return entries
        except Exception:
            return [ArchiveEntry(name=os.path.basename(self.path), size=os.path.getsize(self.path))]

    def _list_control_member(self):
        ctrl_member = self._get_control_member()
        if not ctrl_member:
            return []
        try:
            data = self._extract_member_data(ctrl_member)
        except RuntimeError:
            return []
        try:
            entries = []
            with self._open_tar_data(data) as tf:
                for info in tf.getmembers():
                    clean = info.name.lstrip('./')
                    if not clean:
                        continue
                    if not clean.startswith('DEBIAN/'):
                        clean = 'DEBIAN/' + clean
                    entries.append(ArchiveEntry(
                        name=clean, size=info.size, is_dir=info.isdir(),
                        modified=info.mtime,
                    ))
            return entries
        except Exception:
            return []

    def list_contents(self):
        entries = self._list_via_dpkg()
        if entries is not None:
            ctrl_entries = self._list_control_member()
            if ctrl_entries:
                seen = {e.name for e in entries}
                for ce in ctrl_entries:
                    if ce.name not in seen:
                        entries.append(ce)
            return entries
        entries = self._list_via_ar()
        ctrl_entries = self._list_control_member()
        if ctrl_entries:
            seen = {e.name for e in entries}
            for ce in ctrl_entries:
                if ce.name not in seen:
                    entries.append(ce)
        return entries

    def _extract_control_member_entry(self, entry_name, dest):
        ctrl_member = self._get_control_member()
        if not ctrl_member:
            raise RuntimeError("No control member found in .deb")
        rel_name = entry_name[len('DEBIAN/'):]
        data = self._extract_member_data(ctrl_member)
        with self._open_tar_data(data) as tf:
            candidates = [rel_name, './' + rel_name, 'DEBIAN/' + rel_name]
            member = None
            for c in candidates:
                try:
                    member = tf.getmember(c)
                    break
                except KeyError:
                    continue
            if member is None:
                raise KeyError(f"'{rel_name}' not found in control member (tried {candidates})")
            tf.extract(member, path=dest)

    def extract(self, members=None, dest='.', progress_cb=None):
        os.makedirs(dest, exist_ok=True)
        if shutil.which('dpkg-deb'):
            if members:
                data_member = self._get_data_member()
                if not data_member:
                    raise RuntimeError("No data member found in .deb")
                ctrl_needed = [m for m in members if m.startswith('DEBIAN/')]
                data_needed = [m for m in members if not m.startswith('DEBIAN/')]
                if data_needed:
                    self._extract_member_tar(data_member, dest)
                for cn in ctrl_needed:
                    ctrl_dest = os.path.join(dest, 'DEBIAN')
                    os.makedirs(ctrl_dest, exist_ok=True)
                    self._extract_control_member_entry(cn, ctrl_dest)
                total = len(members)
                for i, member in enumerate(members):
                    if progress_cb:
                        progress_cb(i + 1, total, f"Extracting: {member}")
            else:
                if progress_cb:
                    progress_cb(1, 2, "Extracting data...")
                subprocess.run(['dpkg-deb', '--extract', self.path, dest], check=True, timeout=120)
                if progress_cb:
                    progress_cb(2, 2, "Extracting control...")
                ctrl_member = self._get_control_member()
                if ctrl_member:
                    ctrl_dest = os.path.join(dest, 'DEBIAN')
                    os.makedirs(ctrl_dest, exist_ok=True)
                    self._extract_member_tar(ctrl_member, ctrl_dest)
                if progress_cb:
                    progress_cb(1, 1, "Extraction complete")
        else:
            data_member = self._get_data_member()
            if not data_member:
                raise RuntimeError("No data member found in .deb")
            ctrl_needed = [m for m in members] if members else []
            ctrl_needed_actual = [m for m in ctrl_needed if m.startswith('DEBIAN/')]
            data_needed = [m for m in ctrl_needed if not m.startswith('DEBIAN/')]
            if not members or data_needed:
                self._extract_member_tar(data_member, dest)
            if not members or ctrl_needed_actual:
                ctrl_member = self._get_control_member()
                if ctrl_member:
                    if members:
                        for cn in ctrl_needed_actual:
                            ctrl_dest = os.path.join(dest, 'DEBIAN')
                            os.makedirs(ctrl_dest, exist_ok=True)
                            self._extract_control_member_entry(cn, ctrl_dest)
                    else:
                        ctrl_dest = os.path.join(dest, 'DEBIAN')
                        os.makedirs(ctrl_dest, exist_ok=True)
                        self._extract_member_tar(ctrl_member, ctrl_dest)
            if members:
                total = len(members)
                for i, member in enumerate(members):
                    if progress_cb:
                        progress_cb(i + 1, total, f"Extracting: {member}")

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None, options=None):
        if not files:
            raise ValueError("No files to compress")
        tmpdir = tempfile.mkdtemp()
        try:
            total = len(files)
            has_debian = False
            for i, fpath in enumerate(files):
                arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                dest = os.path.join(tmpdir, arcname)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                if os.path.isdir(fpath):
                    shutil.copytree(fpath, dest, dirs_exist_ok=True)
                else:
                    shutil.copy2(fpath, dest)
                if arcname == 'DEBIAN' or arcname.startswith('DEBIAN/'):
                    has_debian = True
                if progress_cb:
                    progress_cb(i + 1, total, f"Staging: {arcname}")
            if not has_debian:
                debian_dir = os.path.join(tmpdir, 'DEBIAN')
                os.makedirs(debian_dir, exist_ok=True)
                control_path = os.path.join(debian_dir, 'control')
                if not os.path.exists(control_path):
                    with open(control_path, 'w') as f:
                        pkg = os.path.splitext(os.path.basename(output_path))[0]
                        f.write(f"Package: {pkg}\n")
                        f.write("Version: 1.0\n")
                        f.write("Architecture: all\n")
                        f.write("Maintainer: Stuffed Beaver <unknown>\n")
                        f.write("Description: Archive created by Stuffed Beaver 3.0\n")
            if not shutil.which('dpkg-deb'):
                ensure_tool('dpkg-deb')
            if shutil.which('dpkg-deb'):
                if progress_cb:
                    progress_cb(total, total, "Building .deb package...")
                subprocess.run(
                    ['dpkg-deb', '--build', tmpdir, output_path],
                    check=True, timeout=120,
                )
            else:
                logger.warning("dpkg-deb not found, constructing .deb manually via ar+tar")
                import io as _io
                debian_binary = b'2.0\n'
                ctrl_member = self._build_control_tar(tmpdir)
                data_member = self._build_data_tar(tmpdir)
                if progress_cb:
                    progress_cb(total, total, "Writing .deb...")
                with open(output_path, 'wb') as f_out:
                    f_out.write(b'!<arch>\n')
                    for name, data in [('debian-binary', debian_binary),
                                       ('control.tar.gz', ctrl_member),
                                       ('data.tar.gz', data_member)]:
                        padded_name = name.ljust(16)
                        size = len(data)
                        size_str = str(size).ljust(10)
                        header = f"{padded_name}{size_str}`\n".encode()
                        f_out.write(header)
                        f_out.write(data)
                        if size % 2:
                            f_out.write(b'\n')
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        if progress_cb:
            progress_cb(1, 1, "Compressed")

    @staticmethod
    def _build_control_tar(tmpdir):
        import tarfile, io
        buf = io.BytesIO()
        debian_dir = os.path.join(tmpdir, 'DEBIAN')
        with tarfile.open(fileobj=buf, mode='w:gz') as tf:
            if os.path.isdir(debian_dir):
                for root, dirs, files in os.walk(debian_dir):
                    for fname in files:
                        fpath = os.path.join(root, fname)
                        arcname = os.path.relpath(fpath, tmpdir)
                        tf.add(fpath, arcname)
        return buf.getvalue()

    @staticmethod
    def _build_data_tar(tmpdir):
        import tarfile, io
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode='w:gz') as tf:
            for item in os.listdir(tmpdir):
                if item == 'DEBIAN':
                    continue
                fpath = os.path.join(tmpdir, item)
                tf.add(fpath, item)
        return buf.getvalue()

    def test(self, progress_cb=None):
        if shutil.which('dpkg-deb'):
            result = subprocess.run(
                ['dpkg-deb', '--info', self.path],
                capture_output=True, text=True, timeout=30,
            )
            ok = result.returncode == 0
        else:
            try:
                names = self._get_member_names()
                ok = 'debian-binary' in names
            except (RuntimeError, OSError):
                ok = False
        if progress_cb:
            progress_cb(1, 1, "Test OK" if ok else "Test FAILED")
        return ok


class RpmArchive(ArchiveBase):
    def open(self):
        pass

    @staticmethod
    def _get_cpio_payload_path(rpm_path):
        tmpdir = tempfile.mkdtemp()
        try:
            if shutil.which('7z'):
                r = subprocess.run(
                    ['7z', 'x', rpm_path, f'-o{tmpdir}', '-y'],
                    capture_output=True, timeout=30,
                )
                if r.returncode != 0:
                    raise RuntimeError(f"7z extraction failed: {r.stderr.decode()}")
                payload_name = os.path.splitext(os.path.basename(rpm_path))[0]
                payload_path = os.path.join(tmpdir, payload_name)
                if not os.path.exists(payload_path):
                    for item in os.listdir(tmpdir):
                        payload_path = os.path.join(tmpdir, item)
                        break
                return payload_path, tmpdir
            else:
                rpm_size = os.path.getsize(rpm_path)
                with open(rpm_path, 'rb') as f:
                    data = f.read()
                if data[:4] != b'\xed\xab\xee\xdb':
                    raise RuntimeError("Not a valid RPM file")
                # Skip lead (96 bytes)
                pos = 96
                # Skip signature header
                def read_header(data, offset):
                    if offset + 16 > len(data):
                        raise RuntimeError("Truncated RPM header")
                    idx_count = struct.unpack('>I', data[offset:offset+4])[0]
                    idx_size = struct.unpack('>I', data[offset+4:offset+8])[0]
                    store_size = struct.unpack('>I', data[offset+8:offset+12])[0]
                    return offset + 16 + idx_count * 16 + idx_size + store_size
                pos = read_header(data, pos)
                while pos % 8:
                    pos += 1
                pos = read_header(data, pos)
                while pos % 8:
                    pos += 1
                payload_data = data[pos:]
                if payload_data[:2] == b'\x1f\x8b':
                    import gzip
                    cpio_data = gzip.decompress(payload_data)
                else:
                    cpio_data = payload_data
                payload_path = os.path.join(tmpdir, 'payload.cpio')
                with open(payload_path, 'wb') as f:
                    f.write(cpio_data)
                return payload_path, tmpdir
        except Exception:
            shutil.rmtree(tmpdir, ignore_errors=True)
            raise

    def list_contents(self):
        if not shutil.which('cpio'):
            ensure_tool('cpio')
        if not shutil.which('cpio'):
            return [ArchiveEntry(name=os.path.basename(self.path), size=os.path.getsize(self.path))]
        payload_path, tmpdir = self._get_cpio_payload_path(self.path)
        try:
            with open(payload_path, 'rb') as f:
                r = subprocess.run(
                    ['cpio', '-it', '--quiet'],
                    stdin=f, capture_output=True, timeout=30,
                )
            if r.returncode != 0:
                raise RuntimeError(f"cpio list failed: {r.stderr.decode()}")
            entries = []
            for line in r.stdout.decode().split('\n'):
                name = line.strip()
                if not name or name == '.':
                    continue
                entries.append(ArchiveEntry(
                    name=name, is_dir=name.endswith('/'),
                ))
            return entries
        except Exception:
            return [ArchiveEntry(name=os.path.basename(self.path), size=os.path.getsize(self.path))]
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def extract(self, members=None, dest='.', progress_cb=None):
        if not shutil.which('cpio'):
            ensure_tool('cpio')
        if not shutil.which('7z'):
            ensure_tool('7z')
        if not shutil.which('cpio') or not shutil.which('7z'):
            raise RuntimeError("cpio and 7z are required for RPM extraction")
        os.makedirs(dest, exist_ok=True)
        payload_path, tmpdir = self._get_cpio_payload_path(self.path)
        try:
            with open(payload_path, 'rb') as f:
                cpio_data = f.read()
            if members:
                total = len(members)
                for i, member in enumerate(members):
                    r = subprocess.run(
                        ['cpio', '-id', '--quiet', member],
                        input=cpio_data, capture_output=True, cwd=dest, timeout=30,
                    )
                    if r.returncode != 0:
                        raise RuntimeError(f"cpio extract failed for {member}: {r.stderr.decode()}")
                    if progress_cb:
                        progress_cb(i + 1, total, f"Extracting: {member}")
            else:
                total = len(self.list_contents()) if progress_cb else 0
                proc = subprocess.Popen(
                    ['cpio', '-idv'],
                    stdin=subprocess.PIPE, cwd=dest,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                )
                import re as _re
                _block_re = _re.compile(r'^\d+\s+blocks?$')
                extracted = 0
                def _reader():
                    nonlocal extracted
                    for raw in iter(proc.stdout.readline, b''):
                        name = raw.decode(errors='replace').strip()
                        if name and not name.startswith('cpio:') and not _block_re.match(name) and name != '.':
                            extracted += 1
                            if progress_cb:
                                progress_cb(min(extracted, total), total, f"Extracting: {name}")
                reader = threading.Thread(target=_reader, daemon=True)
                reader.start()
                proc.stdin.write(cpio_data)
                proc.stdin.close()
                proc.wait()
                reader.join()
                if proc.returncode != 0:
                    raise RuntimeError(f"cpio extract failed (rc={proc.returncode})")
                if progress_cb:
                    progress_cb(total, total, "Extraction complete")
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None, options=None):
        if not files:
            raise ValueError("No files to compress")
        if not shutil.which('cpio'):
            raise RuntimeError("cpio is required for RPM creation")
        tmpdir = tempfile.mkdtemp()
        try:
            total = len(files)
            for i, fpath in enumerate(files):
                arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                dest = os.path.join(tmpdir, arcname)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                if os.path.isdir(fpath):
                    shutil.copytree(fpath, dest, dirs_exist_ok=True)
                else:
                    shutil.copy2(fpath, dest)
                if progress_cb:
                    progress_cb(i + 1, total, f"Staging: {arcname}")
            if progress_cb:
                progress_cb(total, total, "Creating cpio archive...")
            r = subprocess.run(
                'find . -print0 | cpio -0 -o -H newc --quiet',
                shell=True, cwd=tmpdir, capture_output=True, timeout=60,
            )
            if r.returncode != 0:
                raise RuntimeError(f"cpio creation failed: {r.stderr.decode()}")
            cpio_data = r.stdout
            import gzip
            payload = gzip.compress(cpio_data)
            import struct, io
            def build_header(tags):
                store = io.BytesIO()
                ilist = []
                for tag_id, typ, value in tags:
                    if typ == 3:
                        data = struct.pack('>I', value)
                    elif typ == 4:
                        data = value.encode() + b'\x00'
                    elif typ == 6:
                        data = b'\x00'.join(v.encode() for v in value) + b'\x00'
                    elif typ == 7:
                        data = value.encode() + b'\x00'
                    elif typ == 8:
                        data = value
                    else:
                        continue
                    offset = store.tell()
                    store.write(data)
                    ilist.append((tag_id, typ, offset, len(data)))
                store_data = store.getvalue()
                while len(store_data) % 4:
                    store_data += b'\x00'
                idx = io.BytesIO()
                for tag_id, typ, offset, count in ilist:
                    idx.write(struct.pack('>IIII', tag_id, typ, offset, count))
                idx_data = idx.getvalue()
                while len(idx_data) % 4:
                    idx_data += b'\x00'
                hdr = io.BytesIO()
                hdr.write(struct.pack('>IIII', len(ilist), len(idx_data), len(store_data), 0))
                return hdr.getvalue() + idx_data + store_data
            pkg_name = os.path.splitext(os.path.basename(output_path))[0]
            sig_hdr = build_header([
                (62, 8, struct.pack('>Q', len(payload))),
            ])
            while len(sig_hdr) % 8:
                sig_hdr += b'\x00'
            main_hdr = build_header([
                (1000, 4, pkg_name),
                (1001, 4, "1.0"),
                (1002, 4, "1"),
                (1026, 3, 1),
                (1029, 3, 1),
                (1045, 7, f"Archive created by Stuffed Beaver 3.0"),
                (1112, 6, [f"{total} files packaged by Stuffed Beaver 3.0"]),
            ])
            while len(main_hdr) % 8:
                main_hdr += b'\x00'
            name_bytes = pkg_name.encode() + b'\x00'
            if len(name_bytes) > 66:
                name_bytes = name_bytes[:66]
            lead = struct.pack('>4sBBhh',
                b'\xed\xab\xee\xdb', 3, 0, 0, 1)
            lead += name_bytes
            lead += b'\x00' * (66 - len(name_bytes))
            lead += struct.pack('>hh', 1, 5)
            lead += b'\x00' * 16
            if progress_cb:
                progress_cb(total, total, "Writing RPM...")
            with open(output_path, 'wb') as f:
                f.write(lead)
                f.write(sig_hdr)
                f.write(main_hdr)
                f.write(payload)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        if progress_cb:
            progress_cb(1, 1, "Compressed")

    def test(self, progress_cb=None):
        import struct
        try:
            with open(self.path, 'rb') as f:
                magic = f.read(4)
            ok = magic == b'\xed\xab\xee\xdb' and os.path.getsize(self.path) > 96
        except Exception:
            ok = False
        if progress_cb:
            progress_cb(1, 1, "Test OK" if ok else "Test FAILED")
        return ok


class SevenZipReadArchive(ArchiveBase):
    """Generic 7z-based reader for formats 7z can extract but not create."""

    _7z_type = None

    def open(self):
        if not shutil.which('7z'):
            ensure_tool('7z')
            if not shutil.which('7z'):
                raise RuntimeError("7z command not found. Install p7zip-full.")

    def _build_cmd(self, subcmd, extra_args=None):
        cmd = ['7z', subcmd]
        if self._7z_type:
            cmd.append(f'-t{self._7z_type}')
        cmd.append(self.path)
        if extra_args:
            cmd.extend(extra_args)
        if self.password:
            cmd.append(f'-p{self.password}')
        return cmd

    def list_contents(self):
        entries = []
        try:
            cmd = self._build_cmd('l', ['-slt'])
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            archive_basename = os.path.basename(self.path)
            current = {}
            for line in result.stdout.split('\n'):
                line = line.strip()
                if line.startswith('Path = '):
                    current['name'] = line[7:]
                elif line.startswith('Size = '):
                    val = line[7:].strip()
                    current['size'] = int(val) if val else None
                elif line.startswith('Packed Size ='):
                    val = line[13:].strip()
                    current['compressed'] = int(val) if val else None
                elif not line and current:
                    name = current.get('name')
                    sz = current.get('size')
                    entry_basename = os.path.basename(name) if name else ''
                    if name and sz is not None and entry_basename != archive_basename:
                        entries.append(ArchiveEntry(
                            name=name, size=sz,
                            compressed_size=current.get('compressed', 0),
                            is_dir=name.endswith('/'),
                        ))
                    current = {}
            if current:
                name = current.get('name')
                sz = current.get('size')
                entry_basename = os.path.basename(name) if name else ''
                if name and sz is not None and entry_basename != archive_basename:
                    entries.append(ArchiveEntry(
                        name=name, size=sz,
                        compressed_size=current.get('compressed', 0),
                        is_dir=name.endswith('/'),
                    ))
        except subprocess.TimeoutExpired:
            raise RuntimeError("7z listing timed out (60s)")
        except FileNotFoundError:
            raise RuntimeError("7z command not found")
        if not entries:
            entries.append(ArchiveEntry(
                name=os.path.basename(self.path),
                size=os.path.getsize(self.path),
            ))
        return entries

    def extract(self, members=None, dest='.', progress_cb=None):
        os.makedirs(dest, exist_ok=True)
        if members:
            total = len(members)
            for i, m in enumerate(members):
                cmd = self._build_cmd('x', [f'-o{dest}', '-y', m])
                subprocess.run(cmd, check=True, timeout=120)
                if progress_cb:
                    progress_cb(i + 1, total, f"Extracting: {m}")
        else:
            cmd = self._build_cmd('x', [f'-o{dest}', '-y'])
            total = len(self.list_contents()) if progress_cb else 0
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, bufsize=1)
            extracted = 0
            for line in proc.stdout:
                s = line.strip()
                if 'Extracting' in s:
                    extracted += 1
                    if progress_cb and total:
                        progress_cb(min(extracted, total), total, f"Extracting ({extracted}/{total})")
            proc.wait()
            if proc.returncode != 0:
                raise RuntimeError(f"7z extract failed (rc={proc.returncode})")
            if progress_cb:
                progress_cb(1, 1, "Extraction complete")

    def test(self, progress_cb=None):
        try:
            cmd = self._build_cmd('t')
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            ok = result.returncode == 0
        except Exception:
            ok = False
        if progress_cb:
            progress_cb(1, 1, "Test OK" if ok else "Test FAILED")
        return ok

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None, options=None):
        raise RuntimeError(
            "7z cannot create this format. "
            "This format is read-only in Stuffed Beaver 3.0."
        )


def _sanitize_iso9660(name):
    name = name.upper().rstrip('.')
    if not name:
        name = '_'
    result = ''.join(c for c in name if c.isalnum() or c in '._')
    if not result:
        result = '_'
    return result


def _create_iso_with_pycdlib(output_path, source_dir, progress_cb=None):
    import pycdlib
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, joliet=True, rock_ridge='1.09')
    _created_dirs = set()

    def _ensure_dir(rel_parts):
        for i in range(1, len(rel_parts) + 1):
            prefix = tuple(rel_parts[:i])
            if prefix in _created_dirs:
                continue
            iso9660 = '/' + '/'.join(
                _sanitize_iso9660(p)[:31] for p in prefix
            )
            joliet = '/' + '/'.join(rel_parts[:i])
            try:
                iso.add_directory(iso9660, joliet_path=joliet,
                                  rr_name=rel_parts[-1] if i == len(rel_parts) else rel_parts[i-1])
            except Exception:
                pass
            _created_dirs.add(prefix)

    for root, dirs, files in os.walk(source_dir):
        for entry in dirs + files:
            full = os.path.join(root, entry)
            rel_path = os.path.relpath(full, source_dir)
            parts = rel_path.split(os.sep)
            if entry in dirs:
                _ensure_dir(tuple(parts))
            else:
                if len(parts) > 1:
                    _ensure_dir(tuple(parts[:-1]))
                parent_iso = '/'.join(
                    _sanitize_iso9660(p)[:31] for p in parts[:-1]
                )
                iso_name = _sanitize_iso9660(parts[-1])
                if '.' in iso_name:
                    base, _, ext = iso_name.rpartition('.')
                    base = base[:8]
                    ext = ext[:3]
                    iso_name = f'{base}.{ext}' if base else parts[-1][:11]
                else:
                    iso_name = iso_name[:11]
                iso9660 = '/' + (parent_iso + '/' if parent_iso else '') + iso_name + ';1'
                joliet = '/' + rel_path.replace(os.sep, '/')
                try:
                    iso.add_file(full, iso9660, joliet_path=joliet,
                                 rr_name=parts[-1])
                except Exception as e:
                    logger.warning(f"Failed to add {rel_path} to ISO: {e}")
            if progress_cb:
                progress_cb(0, 0, f"Adding: {entry}")

    iso.write(output_path)
    iso.close()


class IsoArchive(SevenZipReadArchive):
    """ISO 9660 disc image - 7z for read, creation requires genisoimage/xorriso."""

    _7z_type = 'iso'

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None, options=None):
        import shutil as _shutil
        tool = _shutil.which('genisoimage') or _shutil.which('mkisofs') or _shutil.which('xorriso')
        if not tool:
            for tool_name in ('genisoimage', 'xorriso', 'mkisofs'):
                ensure_tool(tool_name)
                if _shutil.which(tool_name):
                    tool = tool_name
                    break
        use_pycdlib = False
        if not tool:
            if ensure_tool('pycdlib'):
                use_pycdlib = True
            else:
                raise RuntimeError(
                    "Cannot create ISO image. No ISO creation tool found.\n"
                    "Install one of:\n"
                    "  sudo apt-get install genisoimage\n"
                    "  sudo apt-get install xorriso\n"
                    "Or install pycdlib: pip install pycdlib"
                )
        if not files:
            raise ValueError("No files to add to ISO")
        logger.info(f"IsoArchive.create: output={output_path}, files={len(files)}, tool={tool or 'pycdlib'}")
        tmpdir = tempfile.mkdtemp()
        try:
            total = len(files)
            for i, fpath in enumerate(files):
                arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                dest = os.path.join(tmpdir, arcname)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                if os.path.isdir(fpath):
                    shutil.copytree(fpath, dest, dirs_exist_ok=True)
                else:
                    shutil.copy2(fpath, dest)
                if progress_cb:
                    progress_cb(i + 1, total, f"Staging: {arcname}")
            if progress_cb:
                progress_cb(total, total, "Creating ISO...")
            if use_pycdlib:
                _create_iso_with_pycdlib(output_path, tmpdir, progress_cb)
            elif 'xorriso' in tool:
                subprocess.run(
                    ['xorriso', '-as', 'mkisofs', '-r', '-J', '-o', output_path, tmpdir],
                    check=True, timeout=900,
                )
            else:
                subprocess.run(
                    [tool, '-r', '-J', '-o', output_path, tmpdir],
                    check=True, timeout=900,
                )
            logger.info(f"IsoArchive.create done: {total} files")
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        if progress_cb:
            progress_cb(1, 1, "Compressed")


class WimArchive(SevenZipReadArchive):
    """Windows Imaging Format - full support via 7z."""

    _7z_type = 'wim'

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None, options=None, parallel=False):
        opts = options or ArchiveOptions()
        output_path = os.path.abspath(output_path)
        logger.info(f"WimArchive.create: output={output_path}, files={len(files)}")
        if not shutil.which('7z'):
            ensure_tool('7z')
        if not shutil.which('7z'):
            raise RuntimeError("7z command not found. Install p7zip-full.")
        tmpdir = tempfile.mkdtemp()
        try:
            if parallel:
                from damm import parallel_stage_files
                staging = parallel_stage_files(files, tmpdir, arcname_cb, progress_cb)
            else:
                staging = []
                for i, fpath in enumerate(files):
                    if not os.path.exists(fpath):
                        logger.warning(f"WimArchive: file missing, skipping: {fpath!r}")
                        continue
                    arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                    dest = os.path.join(tmpdir, arcname)
                    try:
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        if os.path.isdir(fpath):
                            shutil.copytree(fpath, dest, dirs_exist_ok=True)
                        else:
                            shutil.copy2(fpath, dest)
                    except FileNotFoundError:
                        logger.warning(f"WimArchive: file deleted during staging, skipping: {fpath!r}")
                        continue
                    staging.append(dest)
                    if progress_cb:
                        progress_cb(i + 1, len(files), f"Staging: {arcname}")
            if not staging:
                raise RuntimeError("No files to add to archive")
            _7z_args = ['7z', 'a', '-twim', '-y', '-spf']
            level = max(0, min(9, opts.compression_level))
            _7z_args.append(f'-mx{level}')
            if opts.password:
                _7z_args.append(f'-p{opts.password}')
            if opts.threads > 0:
                _7z_args.append(f'-mmt{opts.threads}')
            if opts.split_volumes and opts.volume_size_mb > 0:
                _7z_args.append(f'-v{opts.volume_size_mb}M')
            _7z_args.append(output_path)
            rel_staging = [os.path.relpath(p, tmpdir) for p in staging]
            _7z_args.extend(rel_staging)
            _safe = [a if not a.startswith('-p') else a[:3] + '***' for a in _7z_args]
            logger.debug(f"7z wim cmd: {' '.join(_safe)}")
            proc = subprocess.Popen(_7z_args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, bufsize=1, cwd=tmpdir)
            total_files = len(staging)
            compressed = 0
            for line in proc.stdout:
                s = line.strip()
                if s.startswith('Compressing '):
                    compressed += 1
                    if progress_cb:
                        progress_cb(compressed, total_files, f"Compressing ({compressed}/{total_files})")
                logger.debug(f"wim7z: {s}")
            proc.wait()
            if proc.returncode != 0:
                raise RuntimeError(f"7z wim create failed (rc={proc.returncode})")
            logger.info(f"WimArchive.create done: {len(staging)} files")
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        if progress_cb:
            progress_cb(1, 1, "Compressed")


class SquashfsArchive(SevenZipReadArchive):
    """SquashFS - 7z for read, mksquashfs for create."""

    _7z_type = 'squashfs'

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None, options=None):
        if not files:
            raise ValueError("No files to compress")
        if not shutil.which('mksquashfs'):
            ensure_tool('mksquashfs')
            if not shutil.which('mksquashfs'):
                raise RuntimeError(
                    "mksquashfs not found. Install: sudo apt-get install squashfs-tools"
                )
        opts = options or ArchiveOptions()
        logger.info(f"SquashfsArchive.create: output={output_path}, files={len(files)}")
        tmpdir = tempfile.mkdtemp()
        try:
            total = len(files)
            for i, fpath in enumerate(files):
                arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                dest = os.path.join(tmpdir, arcname)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                if os.path.isdir(fpath):
                    shutil.copytree(fpath, dest, dirs_exist_ok=True)
                else:
                    shutil.copy2(fpath, dest)
                if progress_cb:
                    progress_cb(i + 1, total, f"Staging: {arcname}")
            if progress_cb:
                progress_cb(total, total, "Creating SquashFS...")
            level = max(1, min(9, opts.compression_level))
            comp_name = 'gzip'
            if level >= 7:
                comp_name = 'xz'
            subprocess.run(
                ['mksquashfs', tmpdir, output_path,
                 '-comp', comp_name,
                 '-noappend', '-all-root', '-b', '131072'],
                check=True, timeout=900,
            )
            logger.info(f"SquashfsArchive.create done")
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        if progress_cb:
            progress_cb(1, 1, "Compressed")


ARCHIVE_CLASSES = {
    'zipfile': ZipArchive,
    'tarfile': TarArchive,
    'rarfile': RarArchive,
    'patool': PatoolArchive,
    'pylzma': SevenZipArchive,
    'gzip': GzipOnlyArchive,
    'bz2': GzipOnlyArchive,
    'lzma': GzipOnlyArchive,
    'compress': CompressArchive,
    'cpio': CpioArchive,
    'lzip': LzipArchive,
    'arj': ArjArchive,
    'tar_zst': TarZstArchive,
    'deb': DebArchive,
    'wim7z': WimArchive,
    'squashfs': SquashfsArchive,
    'sevenzip_read': SevenZipReadArchive,
    'iso': IsoArchive,
    'zoo': ZooArchive,
}


def get_archive_for_path(path, mode='r', password=None):
    path_lower = path.lower()
    path_str = str(path)

    zip_aliases = ('.zip', '.cbz', '.jar', '.war', '.ear', '.apk', '.aab', '.ipa',
                   '.xpi', '.crx', '.odt', '.ods', '.odp', '.odg', '.odf',
                   '.docx', '.docm', '.dotx', '.dotm',
                   '.xlsx', '.xlsm', '.xltx', '.xltm',
                   '.pptx', '.ppsm', '.ppsx', '.potx', '.potm', '.ppam',
                   '.sldx', '.thmx', '.epub')
    if path_lower.endswith(zip_aliases):
        if mode == 'w':
            return ZipArchive.__new__(ZipArchive)
        return ZipArchive(path, mode, password)

    if path_lower.endswith('.rar') or path_lower.endswith('.cbr'):
        try:
            return RarArchive(path, mode, password)
        except Exception:
            if HAS_PATOOL:
                return PatoolArchive(path, mode, password)

    is_tar = any(path_lower.endswith(e) for e in
                 ['.tar', '.tar.gz', '.tgz', '.tar.bz2', '.tbz2', '.tbz',
                  '.tar.xz', '.txz'])
    if is_tar:
        return TarArchive(path, mode, password)

    is_single = path_lower.endswith(('.gz', '.bz2', '.xz', '.lzma', '.dz'))
    if is_single and not any(path_lower.endswith(e) for e in
                              ['.tar.gz', '.tar.bz2', '.tar.xz']):
        return GzipOnlyArchive(path, mode, password)

    if path_lower.endswith('.7z') or path_lower.endswith('.cb7'):
        return SevenZipArchive(path, mode, password)

    if path_lower.endswith('.z'):
        return CompressArchive(path, mode, password)

    if path_lower.endswith('.lz'):
        return LzipArchive(path, mode, password)

    if path_lower.endswith('.deb'):
        return DebArchive(path, mode, password)

    if path_lower.endswith('.rpm'):
        return RpmArchive(path, mode, password)

    if path_lower.endswith(('.lzh', '.lha')):
        return LzhArchive(path, mode, password)

    if path_lower.endswith('.dms'):
        return DmsArchive(path, mode, password)

    for ext, (fmt_name, fmt_info) in FORMAT_BY_EXT.items():
        if path_lower.endswith(ext):
            backend = fmt_info['backends'][0]
            cls = ARCHIVE_CLASSES.get(backend, PatoolArchive)
            return cls(path, mode, password)

    if HAS_PATOOL:
        return PatoolArchive(path, mode, password)

    raise ValueError(f"Unknown archive format: {path}")


class LzhArchive(ArchiveBase):
    def open(self):
        pass

    def _run_7z(self, args, timeout=60):
        if not shutil.which('7z'):
            ensure_tool('p7zip-full')
        return subprocess.run(['7z'] + args, capture_output=True, text=True, timeout=timeout)

    def list_contents(self):
        entries = []
        result = self._run_7z(['l', self.path])
        if result.returncode != 0:
            raise RuntimeError(f"7z lzh list failed: {result.stderr.strip()}")
        lines = result.stdout.split('\n')
        in_table = False
        for line in lines:
            if line.startswith('-------------------'):
                if not in_table:
                    in_table = True
                    continue
                else:
                    break
            if not in_table:
                continue
            parts = line.split()
            if len(parts) < 5:
                continue
            date_str, time_str, attr = parts[0], parts[1], parts[2]
            try:
                size = int(parts[3])
                csize = int(parts[4])
            except ValueError:
                continue
            name = ' '.join(parts[5:])
            entries.append(ArchiveEntry(
                name=name,
                is_dir=attr.startswith('D'),
                size=size,
                compressed_size=csize,
            ))
        return entries

    def extract(self, members=None, dest='.', progress_cb=None):
        os.makedirs(dest, exist_ok=True)
        if members:
            total = len(members)
            for i, m in enumerate(members):
                result = self._run_7z(['x', self.path, m, f'-o{dest}', '-y'], timeout=120)
                if result.returncode != 0:
                    raise RuntimeError(f"7z lzh extract failed for {m}: {result.stderr.strip()}")
                if progress_cb:
                    progress_cb(i + 1, total, f"Extracting: {m}")
        else:
            result = self._run_7z(['x', self.path, f'-o{dest}', '-y'], timeout=120)
            if result.returncode != 0 and 'Can not open' not in result.stderr:
                raise RuntimeError(f"7z lzh extract failed: {result.stderr.strip()}")
            if progress_cb:
                progress_cb(1, 1, "Extraction complete")

    def test(self, progress_cb=None):
        result = self._run_7z(['t', self.path], timeout=120)
        ok = result.returncode == 0 and 'Everything is Ok' in result.stdout
        if progress_cb:
            progress_cb(1, 1, "Test OK" if ok else "Test FAILED")
        return ok

    @staticmethod
    def _crc16_arc(data):
        crc = 0
        for byte in data:
            crc ^= byte
            for _ in range(8):
                if crc & 1:
                    crc = (crc >> 1) ^ 0xA001
                else:
                    crc >>= 1
        return crc & 0xFFFF

    @staticmethod
    def _make_entry(filename, data):
        import struct
        name_bytes = filename.encode('ascii')
        name_len = len(name_bytes)
        data_len = len(data)
        pack_size = data_len
        orig_size = data_len
        crc = LzhArchive._crc16_arc(data)
        extended = b'U' + struct.pack('<HB', 3, 0)

        header_content = struct.pack('<5sIIHHBBB',
            b'-lh0-', pack_size, orig_size,
            0xa303, 0x105d,
            0x20, 0, name_len
        ) + name_bytes + struct.pack('<H', crc) + extended

        header_len = len(header_content)
        checksum = sum(header_content[:header_len]) & 0xff

        return struct.pack('<BB', header_len, checksum) + header_content + data

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None, options=None, parallel=False):
        import tempfile
        opts = options or ArchiveOptions()
        logger.info(f"LzhArchive.create: output={output_path}, files={len(files)}")

        tmpdir = tempfile.mkdtemp()
        try:
            if parallel:
                from damm import parallel_stage_files
                staging = parallel_stage_files(files, tmpdir, arcname_cb, progress_cb)
            else:
                staging = []
                total = len(files)
                for i, fpath in enumerate(files):
                    if not os.path.exists(fpath):
                        logger.warning(f"LzhArchive: file missing, skipping: {fpath!r}")
                        continue
                    arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                    dest = os.path.join(tmpdir, arcname)
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    if os.path.isdir(fpath):
                        shutil.copytree(fpath, dest, dirs_exist_ok=True)
                    else:
                        shutil.copy2(fpath, dest)
                    staging.append(dest)
                    if progress_cb:
                        progress_cb(i + 1, total, f"Staging: {arcname}")
            if not staging:
                raise RuntimeError("No files to add to archive")

            with open(output_path, 'wb') as f:
                for i, src in enumerate(staging):
                    arcname = os.path.relpath(src, tmpdir)
                    with open(src, 'rb') as sf:
                        data = sf.read()
                    entry = LzhArchive._make_entry(arcname, data)
                    f.write(entry)
                    if progress_cb:
                        progress_cb(i + 1, len(staging), f"Adding: {arcname}")

            logger.info(f"LzhArchive.create done: {len(staging)} files")
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


class DmsArchive(ArchiveBase):
    HEADER_LEN = 56
    TRACK_HEADER_LEN = 20

    MODE_NAMES = {0: 'NOCOMP', 1: 'SIMPLE', 2: 'QUICK', 3: 'MEDIUM',
                  4: 'DEEP', 5: 'HEAVY1', 6: 'HEAVY2'}

    DISK_TYPES = {0: 'AmigaOS OFS', 1: 'AmigaOS OFS', 2: 'AmigaOS FFS',
                  3: 'AmigaOS International OFS', 4: 'AmigaOS International FFS',
                  5: 'AmigaOS DirCache OFS', 6: 'AmigaOS DirCache FFS', 7: 'FMS'}

    _crc16_table = None

    def __init__(self, path, mode='r', password=None):
        super().__init__(path, mode, password)
        self._data = None
        self._global_hdr = None
        self._hdr_crc_ok = True
        self.header = {}
        self.tracks = []
        self._reinit_decrunchers()

    @staticmethod
    def _ensure_crc_table():
        if DmsArchive._crc16_table is not None:
            return
        table = []
        for i in range(256):
            crc = i
            for _ in range(8):
                if crc & 1:
                    crc = (crc >> 1) ^ 0xA001
                else:
                    crc >>= 1
            table.append(crc & 0xFFFF)
        DmsArchive._crc16_table = table

    @staticmethod
    def _crc16(data):
        DmsArchive._ensure_crc_table()
        table = DmsArchive._crc16_table
        crc = 0
        for byte in data:
            crc = table[(crc ^ byte) & 0xFF] ^ (crc >> 8)
        return crc & 0xFFFF

    @staticmethod
    def _checksum(data):
        s = 0
        for byte in data:
            s += byte
        return s & 0xFFFF

    def _reinit_decrunchers(self):
        self._text_buf = bytearray(0x4000)
        self._text_loc = 0
        self._deep_freq = None
        self._deep_son = None
        self._deep_prnt = None
        self._deep_tabs_init = False
        self._heavy_left = None
        self._heavy_right = None
        self._heavy_c_len = None
        self._heavy_pt_len = None
        self._heavy_c_table = None
        self._heavy_pt_table = None
        self._heavy_np = 0
        self._heavy_lastlen = 0

    @staticmethod
    def _unpack_rle(data, out_len):
        out = bytearray()
        i = 0
        while len(out) < out_len:
            a = data[i]
            i += 1
            if a != 0x90:
                out.append(a)
            elif i >= len(data) or data[i] == 0:
                out.append(0x90)
                if i < len(data):
                    i += 1
            else:
                b = data[i]
                i += 1
                a = data[i]
                i += 1
                if b == 0xFF:
                    n = (data[i] << 8) | data[i + 1]
                    i += 2
                else:
                    n = b
                remain = out_len - len(out)
                if n > remain:
                    n = remain
                out.extend([a] * n)
        return bytes(out)

    @staticmethod
    def _pack_rle(data):
        out = bytearray()
        i = 0
        n = len(data)
        while i < n:
            if data[i] == 0x90:
                run_val = data[i]
                run_len = 1
                i += 1
                while i < n and data[i] == run_val and run_len < 0xFFFF:
                    run_len += 1
                    i += 1
                out.append(0x90)
                if run_len == 1:
                    out.append(0x00)
                elif run_len < 0xFF:
                    out.append(run_len)
                    out.append(run_val)
                else:
                    out.append(0xFF)
                    out.append((run_len >> 8) & 0xFF)
                    out.append(run_len & 0xFF)
                    out.append(run_val)
            else:
                run_start = i
                run_val = data[i]
                i += 1
                while i < n and data[i] == run_val and (i - run_start) < 0xFFFF:
                    i += 1
                run_len = i - run_start
                if run_len < 3 or (run_val == 0x90):
                    for _ in range(run_len):
                        out.append(run_val)
                else:
                    out.append(0x90)
                    if run_len < 0xFF:
                        out.append(run_len)
                    else:
                        out.append(0xFF)
                        out.append((run_len >> 8) & 0xFF)
                        out.append(run_len & 0xFF)
                    out.append(run_val)
        return bytes(out)

    @staticmethod
    def _unpack_quick(data, out_len):
        out = bytearray()
        text_buf = bytearray(256)
        text_loc = 251
        bitbuf = 0
        bitcount = 0
        i = 0
        n = len(data)
        def getbits(k):
            nonlocal bitbuf, bitcount, i
            while bitcount < k:
                if i < n:
                    bitbuf = (bitbuf << 8) | data[i]
                    i += 1
                bitcount += 8
            return (bitbuf >> (bitcount - k)) & ((1 << k) - 1)
        def dropbits(k):
            nonlocal bitbuf, bitcount
            bitbuf &= (1 << (bitcount - k)) - 1
            bitcount -= k
            nonlocal i
            while bitcount < 16 and i < n:
                bitbuf = (bitbuf << 8) | data[i]
                i += 1
                bitcount += 8
        while len(out) < out_len:
            if getbits(1) != 0:
                dropbits(1)
                b = getbits(8)
                dropbits(8)
                text_buf[text_loc & 0xFF] = b
                out.append(b)
                text_loc = (text_loc + 1) & 0xFF
            else:
                dropbits(1)
                j = getbits(2) + 2
                dropbits(2)
                k = getbits(8)
                dropbits(8)
                src_pos = (text_loc - k - 1) & 0xFF
                for _ in range(j):
                    b = text_buf[src_pos & 0xFF]
                    src_pos = (src_pos + 1) & 0xFF
                    text_buf[text_loc & 0xFF] = b
                    out.append(b)
                    text_loc = (text_loc + 1) & 0xFF
        return bytes(out)

    @staticmethod
    def _unpack_medium(data, out_len):
        d_code = bytes([
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01,
            0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01,
            0x02, 0x02, 0x02, 0x02, 0x02, 0x02, 0x02, 0x02,
            0x02, 0x02, 0x02, 0x02, 0x02, 0x02, 0x02, 0x02,
            0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03,
            0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03,
            0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06,
            0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07,
            0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08,
            0x09, 0x09, 0x09, 0x09, 0x09, 0x09, 0x09, 0x09,
            0x0A, 0x0A, 0x0A, 0x0A, 0x0A, 0x0A, 0x0A, 0x0A,
            0x0B, 0x0B, 0x0B, 0x0B, 0x0B, 0x0B, 0x0B, 0x0B,
            0x0C, 0x0C, 0x0C, 0x0C, 0x0D, 0x0D, 0x0D, 0x0D,
            0x0E, 0x0E, 0x0E, 0x0E, 0x0F, 0x0F, 0x0F, 0x0F,
            0x10, 0x10, 0x10, 0x10, 0x11, 0x11, 0x11, 0x11,
            0x12, 0x12, 0x12, 0x12, 0x13, 0x13, 0x13, 0x13,
            0x14, 0x14, 0x14, 0x14, 0x15, 0x15, 0x15, 0x15,
            0x16, 0x16, 0x16, 0x16, 0x17, 0x17, 0x17, 0x17,
            0x18, 0x18, 0x19, 0x19, 0x1A, 0x1A, 0x1B, 0x1B,
            0x1C, 0x1C, 0x1D, 0x1D, 0x1E, 0x1E, 0x1F, 0x1F,
            0x20, 0x20, 0x21, 0x21, 0x22, 0x22, 0x23, 0x23,
            0x24, 0x24, 0x25, 0x25, 0x26, 0x26, 0x27, 0x27,
            0x28, 0x28, 0x29, 0x29, 0x2A, 0x2A, 0x2B, 0x2B,
            0x2C, 0x2C, 0x2D, 0x2D, 0x2E, 0x2E, 0x2F, 0x2F,
            0x30, 0x31, 0x32, 0x33, 0x34, 0x35, 0x36, 0x37,
            0x38, 0x39, 0x3A, 0x3B, 0x3C, 0x3D, 0x3E, 0x3F,
        ])
        d_len = bytes([
            0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03,
            0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03,
            0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03,
            0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03,
            0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,
            0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,
            0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,
            0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,
            0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,
            0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06,
            0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06,
            0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06,
            0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06,
            0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06,
            0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06,
            0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07,
            0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07,
            0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07,
            0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07,
            0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07,
            0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07,
            0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08,
            0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08,
        ])
        out = bytearray()
        text_buf = bytearray(0x3FC8)
        text_loc = 0x3FBE
        bitbuf = 0
        bitcount = 0
        i = 0
        n = len(data)
        def getbits(k):
            nonlocal bitbuf, bitcount, i
            while bitcount < k:
                if i < n:
                    bitbuf = (bitbuf << 8) | data[i]
                    i += 1
                bitcount += 8
            return (bitbuf >> (bitcount - k)) & ((1 << k) - 1)
        def dropbits(k):
            nonlocal bitbuf, bitcount, i
            bitbuf &= (1 << (bitcount - k)) - 1
            bitcount -= k
            while bitcount < 16 and i < n:
                bitbuf = (bitbuf << 8) | data[i]
                i += 1
                bitcount += 8
        while len(out) < out_len:
            if getbits(1):
                dropbits(1)
                b = getbits(8)
                dropbits(8)
                text_buf[text_loc & 0x3FFF] = b
                out.append(b)
                text_loc = (text_loc + 1) & 0x3FFF
            else:
                dropbits(1)
                c = getbits(8)
                dropbits(8)
                j = d_code[c] + 3
                u = d_len[c]
                c2 = ((c << u) | getbits(u)) & 0xFF
                dropbits(u)
                u2 = d_len[c2]
                c3 = ((d_code[c2] << 8) | (((c2 << u2) | getbits(u2)) & 0xFF))
                dropbits(u2)
                src_pos = (text_loc - c3 - 1) & 0x3FFF
                for _ in range(j):
                    b = text_buf[src_pos & 0x3FFF]
                    src_pos = (src_pos + 1) & 0x3FFF
                    text_buf[text_loc & 0x3FFF] = b
                    out.append(b)
                    text_loc = (text_loc + 1) & 0x3FFF
        return bytes(out)

    def _unpack_deep(self, data, out_len):
        d_code = bytes([
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01,
            0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01,
            0x02, 0x02, 0x02, 0x02, 0x02, 0x02, 0x02, 0x02,
            0x02, 0x02, 0x02, 0x02, 0x02, 0x02, 0x02, 0x02,
            0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03,
            0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03,
            0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06,
            0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07,
            0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08,
            0x09, 0x09, 0x09, 0x09, 0x09, 0x09, 0x09, 0x09,
            0x0A, 0x0A, 0x0A, 0x0A, 0x0A, 0x0A, 0x0A, 0x0A,
            0x0B, 0x0B, 0x0B, 0x0B, 0x0B, 0x0B, 0x0B, 0x0B,
            0x0C, 0x0C, 0x0C, 0x0C, 0x0D, 0x0D, 0x0D, 0x0D,
            0x0E, 0x0E, 0x0E, 0x0E, 0x0F, 0x0F, 0x0F, 0x0F,
            0x10, 0x10, 0x10, 0x10, 0x11, 0x11, 0x11, 0x11,
            0x12, 0x12, 0x12, 0x12, 0x13, 0x13, 0x13, 0x13,
            0x14, 0x14, 0x14, 0x14, 0x15, 0x15, 0x15, 0x15,
            0x16, 0x16, 0x16, 0x16, 0x17, 0x17, 0x17, 0x17,
            0x18, 0x18, 0x19, 0x19, 0x1A, 0x1A, 0x1B, 0x1B,
            0x1C, 0x1C, 0x1D, 0x1D, 0x1E, 0x1E, 0x1F, 0x1F,
            0x20, 0x20, 0x21, 0x21, 0x22, 0x22, 0x23, 0x23,
            0x24, 0x24, 0x25, 0x25, 0x26, 0x26, 0x27, 0x27,
            0x28, 0x28, 0x29, 0x29, 0x2A, 0x2A, 0x2B, 0x2B,
            0x2C, 0x2C, 0x2D, 0x2D, 0x2E, 0x2E, 0x2F, 0x2F,
            0x30, 0x31, 0x32, 0x33, 0x34, 0x35, 0x36, 0x37,
            0x38, 0x39, 0x3A, 0x3B, 0x3C, 0x3D, 0x3E, 0x3F,
        ])
        d_len = bytes([
            0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03,
            0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03,
            0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03,
            0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03, 0x03,
            0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,
            0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,
            0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,
            0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,
            0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,
            0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05, 0x05,
            0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06,
            0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06,
            0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06,
            0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06,
            0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06,
            0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06, 0x06,
            0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07,
            0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07,
            0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07,
            0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07,
            0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07,
            0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07, 0x07,
            0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08,
            0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08,
        ])
        text_buf = self._text_buf
        text_loc = self._text_loc
        N_CHAR = 314
        T = 627
        R = 626
        MAX_FREQ = 0x8000
        bitbuf = 0
        bitcount = 0
        i = 0
        n = len(data)

        def getbits(k):
            nonlocal bitbuf, bitcount, i
            while bitcount < k:
                if i < n:
                    bitbuf = (bitbuf << 8) | data[i]
                    i += 1
                bitcount += 8
            return (bitbuf >> (bitcount - k)) & ((1 << k) - 1)

        def dropbits(k):
            nonlocal bitbuf, bitcount, i
            bitbuf &= (1 << (bitcount - k)) - 1
            bitcount -= k
            while bitcount < 16 and i < n:
                bitbuf = (bitbuf << 8) | data[i]
                i += 1
                bitcount += 8

        if not self._deep_tabs_init:
            freq = [0] * (T + 1)
            son = [0] * T
            prnt = [0] * (T + N_CHAR)
            for idx in range(N_CHAR):
                freq[idx] = 1
                son[idx] = idx + T
                prnt[idx + T] = idx
            ii = 0
            jj = N_CHAR
            while jj <= R:
                freq[jj] = freq[ii] + freq[ii + 1]
                son[jj] = ii
                prnt[ii] = jj
                prnt[ii + 1] = jj
                ii += 2
                jj += 1
            freq[T] = 0xFFFF
            prnt[R] = 0
            self._deep_freq = freq
            self._deep_son = son
            self._deep_prnt = prnt
            self._deep_tabs_init = True
        else:
            freq = self._deep_freq
            son = self._deep_son
            prnt = self._deep_prnt

        def reconst():
            nonlocal freq, son, prnt
            j = 0
            for idx in range(T):
                if son[idx] >= T:
                    freq[j] = (freq[idx] + 1) // 2
                    son[j] = son[idx]
                    j += 1
            for idx in range(j, T):
                freq[idx] = 0
            ii = 0
            jj = N_CHAR
            while jj < T:
                kk = ii + 1
                f = freq[ii] + freq[kk]
                insert_pos = jj - 1
                while f < freq[insert_pos]:
                    insert_pos -= 1
                insert_pos += 1
                for ll in range(jj, insert_pos, -1):
                    freq[ll] = freq[ll - 1]
                    son[ll] = son[ll - 1]
                freq[insert_pos] = f
                son[insert_pos] = ii
                ii += 2
                jj += 1
            for idx in range(T):
                k = son[idx]
                if k >= T:
                    prnt[k] = idx
                else:
                    prnt[k] = idx
                    prnt[k + 1] = idx

        def update(c):
            nonlocal freq, son, prnt
            if freq[R] == MAX_FREQ:
                reconst()
            c = prnt[c + T]
            while True:
                freq[c] += 1
                k = freq[c]
                l = c + 1
                if k > freq[l]:
                    while k > freq[l + 1]:
                        l += 1
                    freq[c] = freq[l]
                    freq[l] = k
                    ii = son[c]
                    prnt[ii] = l
                    if ii < T:
                        prnt[ii + 1] = l
                    jj = son[l]
                    son[l] = ii
                    prnt[jj] = c
                    if jj < T:
                        prnt[jj + 1] = c
                    son[c] = jj
                    c = l
                c = prnt[c]
                if c == 0:
                    break

        out = bytearray()
        while len(out) < out_len:
            c = son[R]
            while c < T:
                c = son[c + getbits(1)]
                dropbits(1)
            c -= T
            update(c)
            if c < 256:
                text_buf[text_loc & 0x3FFF] = c
                out.append(c)
                text_loc = (text_loc + 1) & 0x3FFF
            else:
                j = c - 255 + 2
                ii = getbits(8)
                dropbits(8)
                pos = (d_code[ii] << 8) | (((ii << d_len[ii]) | getbits(d_len[ii])) & 0xFF)
                dropbits(d_len[ii])
                src = (text_loc - pos - 1) & 0x3FFF
                for _ in range(j):
                    b = text_buf[src & 0x3FFF]
                    text_buf[text_loc & 0x3FFF] = b
                    out.append(b)
                    text_loc = (text_loc + 1) & 0x3FFF
                    src = (src + 1) & 0x3FFF
        self._text_buf = text_buf
        self._text_loc = (text_loc + 60) & 0x3FFF
        self._deep_freq = freq
        self._deep_son = son
        self._deep_prnt = prnt
        return bytes(out)

    def _unpack_heavy(self, data, out_len, heavy_flags):
        if heavy_flags & 8:
            np = 15
            bitmask = 0x1FFF
        else:
            np = 14
            bitmask = 0x0FFF
        self._heavy_np = np
        bitbuf = 0
        bitcount = 0
        i = 0
        n = len(data)

        def getbits(k):
            nonlocal bitbuf, bitcount, i
            while bitcount < k:
                b = data[i] if i < n else 0
                i += 1
                bitbuf = (bitbuf << 8) | b
                bitcount += 8
            return (bitbuf >> (bitcount - k)) & ((1 << k) - 1)

        def dropbits(k):
            nonlocal bitbuf, bitcount, i
            bitbuf &= (1 << (bitcount - k)) - 1
            bitcount -= k
            while bitcount < 16:
                b = data[i] if i < n else 0
                i += 1
                bitbuf = (bitbuf << 8) | b
                bitcount += 8

        if heavy_flags & 2:
            nc = getbits(9)
            dropbits(9)
            c_len = [0] * 510
            if nc > 0:
                for idx in range(nc):
                    c_len[idx] = getbits(5)
                    dropbits(5)
                for idx in range(nc, 510):
                    c_len[idx] = 0
                self._make_heavy_table(510, c_len, 12)
            else:
                nc = getbits(9)
                dropbits(9)
                for idx in range(510):
                    c_len[idx] = 0
                self._heavy_c_table = [nc] * 4096
                self._heavy_c_len = c_len

            n_pt = getbits(5)
            dropbits(5)
            pt_len = [0] * 20
            if n_pt > 0:
                for idx in range(n_pt):
                    pt_len[idx] = getbits(4)
                    dropbits(4)
                for idx in range(n_pt, np):
                    pt_len[idx] = 0
                self._make_heavy_table(np, pt_len, 8)
            else:
                n_pt = getbits(5)
                dropbits(5)
                for idx in range(np):
                    pt_len[idx] = 0
                self._heavy_pt_table = [n_pt] * 256
                self._heavy_pt_len = pt_len

        text_buf = self._text_buf
        text_loc = self._text_loc
        out = bytearray()
        lastlen = self._heavy_lastlen
        c_table = self._heavy_c_table
        c_len = self._heavy_c_len
        pt_table = self._heavy_pt_table
        pt_len = self._heavy_pt_len
        left = self._heavy_left
        right = self._heavy_right

        if c_table is None or pt_table is None or c_len is None or pt_len is None:
            raise RuntimeError(
                "HEAVY track requires prior track with Huffman table init (flags&2)"
            )

        while len(out) < out_len:
            j = c_table[getbits(12)]
            if j < 510:
                dropbits(c_len[j])
            else:
                dropbits(12)
                ii = getbits(16)
                m = 0x8000
                while j >= 510:
                    if ii & m:
                        j = right[j]
                    else:
                        j = left[j]
                    m >>= 1
                dropbits(c_len[j] - 12)
            c = j
            if c < 256:
                text_buf[text_loc & bitmask] = c & 0xFF
                out.append(c & 0xFF)
                text_loc = (text_loc + 1) & bitmask
            else:
                j_len = c - 253
                jj = pt_table[getbits(8)]
                if jj < np:
                    dropbits(pt_len[jj])
                else:
                    dropbits(8)
                    ii = getbits(16)
                    m = 0x8000
                    while jj >= np:
                        if ii & m:
                            jj = right[jj]
                        else:
                            jj = left[jj]
                        m >>= 1
                    dropbits(pt_len[jj] - 8)
                if jj != np - 1:
                    if jj > 0:
                        extra = jj - 1
                        jj = getbits(extra) | (1 << extra)
                        dropbits(extra)
                    lastlen = jj
                src = (text_loc - lastlen - 1) & bitmask
                for _ in range(j_len):
                    b = text_buf[src & bitmask]
                    text_buf[text_loc & bitmask] = b
                    if len(out) < out_len:
                        out.append(b)
                    text_loc = (text_loc + 1) & bitmask
                    src = (src + 1) & bitmask

        self._text_buf = text_buf
        self._text_loc = text_loc
        self._heavy_lastlen = lastlen
        return bytes(out)

    def _make_heavy_table(self, nchar, bitlen, tablebits):
        n = nchar
        blen = bitlen
        tblsiz = 1 << tablebits
        table = [0] * tblsiz
        bit = tblsiz // 2
        maxdepth = tablebits + 1
        depth = 1
        level = 1
        c = -1
        codeword = 0
        TabErr = False
        avail = nchar
        if self._heavy_left is None:
            self._heavy_left = [0] * (2 * 510 - 1 + 9)
            self._heavy_right = [0] * (2 * 510 - 1 + 9)
        left = self._heavy_left
        right = self._heavy_right

        def mktbl():
            nonlocal depth, level, c, codeword, avail, TabErr, bit
            i = 0
            if TabErr:
                return 0
            if level == depth:
                while True:
                    c += 1
                    if c >= n:
                        break
                    if blen[c] == level:
                        j = codeword
                        codeword += bit
                        if codeword > tblsiz:
                            TabErr = True
                            return 0
                        while j < codeword:
                            table[j] = c
                            j += 1
                        return c
                c = -1
                level += 1
                bit >>= 1
            depth += 1
            if depth < maxdepth:
                mktbl()
                mktbl()
            elif depth > 32:
                TabErr = True
            else:
                i = avail
                avail += 1
                if avail > 2 * nchar - 1:
                    TabErr = True
                    return 0
                left[i] = mktbl()
                right[i] = mktbl()
                if codeword >= tblsiz:
                    TabErr = True
                    return 0
                if depth == maxdepth:
                    table[codeword] = i
                    codeword += 1
            depth -= 1
            return i

        mktbl()
        if TabErr:
            raise RuntimeError("make_table failed (left)")
        mktbl()
        if TabErr:
            raise RuntimeError("make_table failed (right)")
        if codeword != tblsiz:
            raise RuntimeError(
                f"make_table failed: codeword={codeword} != tblsiz={tblsiz}"
            )
        self._heavy_left = left
        self._heavy_right = right
        if tablebits == 12:
            self._heavy_c_table = table
            self._heavy_c_len = bytes(blen)
        else:
            self._heavy_pt_table = table
            self._heavy_pt_len = bytes(blen)

    def open(self):
        if self.mode not in ('r', 'rb'):
            return
        import struct
        with open(self.path, 'rb') as f:
            raw = f.read()
        self._data = raw
        if len(raw) < self.HEADER_LEN:
            raise ValueError(f"File too small for DMS header: {self.path}")
        if raw[:4] != b'DMS!':
            raise ValueError(f"Not a DMS file: {self.path}")

        hdr = raw[:self.HEADER_LEN]
        self._global_hdr = hdr

        stored_crc = struct.unpack('>H', hdr[54:56])[0]
        computed_crc = self._crc16(hdr[4:54])
        self._hdr_crc_ok = stored_crc == computed_crc

        geninfo = struct.unpack('>H', hdr[10:12])[0]
        date_val = struct.unpack('>I', hdr[12:16])[0]
        lowtrack = struct.unpack('>H', hdr[16:18])[0]
        hightrack = struct.unpack('>H', hdr[18:20])[0]
        pkfsize = (hdr[21] << 16) | (hdr[22] << 8) | hdr[23]
        unpkfsize = (hdr[25] << 16) | (hdr[26] << 8) | hdr[27]
        c_version = struct.unpack('>H', hdr[46:48])[0]
        version_needed = struct.unpack('>H', hdr[48:50])[0]
        disktype = struct.unpack('>H', hdr[50:52])[0]
        cmode = struct.unpack('>H', hdr[52:54])[0]

        self.header = {
            'geninfo': geninfo,
            'date': date_val,
            'lowtrack': lowtrack,
            'hightrack': hightrack,
            'packed_size': pkfsize,
            'unpacked_size': unpkfsize,
            'creator_version': c_version,
            'version_needed': version_needed,
            'disk_type': disktype,
            'compression_mode': cmode,
            'infobits': geninfo,
            'encrypted': bool(geninfo & 2),
            'hd': bool(geninfo & 16),
            'has_banner': bool(geninfo & 8),
            'has_diz': bool(geninfo & 256),
            'hdr_crc_ok': self._hdr_crc_ok,
        }

        self.tracks = []
        pos = self.HEADER_LEN
        while pos < len(raw):
            if raw[pos:pos+2] != b'TR':
                if self.tracks:
                    break
                pos += 1
                continue
            th = raw[pos:pos + self.TRACK_HEADER_LEN]
            if len(th) < self.TRACK_HEADER_LEN:
                break
            number = struct.unpack('>H', th[2:4])[0]
            pklen1 = struct.unpack('>H', th[6:8])[0]
            pklen2 = struct.unpack('>H', th[8:10])[0]
            unpklen = struct.unpack('>H', th[10:12])[0]
            flags = th[12]
            cmode_trk = th[13]
            usum = struct.unpack('>H', th[14:16])[0]
            dcrc = struct.unpack('>H', th[16:18])[0]
            hcrc_stored = struct.unpack('>H', th[18:20])[0]
            hcrc_calc = self._crc16(th[:18])
            hcrc_ok = hcrc_stored == hcrc_calc
            pos += self.TRACK_HEADER_LEN
            track_data = raw[pos:pos + pklen1]
            pos += pklen1
            dcrc_ok = self._crc16(track_data) == dcrc
            self.tracks.append({
                'number': number,
                'pklen1': pklen1,
                'pklen2': pklen2,
                'unpklen': unpklen,
                'flags': flags,
                'cmode': cmode_trk,
                'usum': usum,
                'dcrc': dcrc,
                'hcrc_stored': hcrc_stored,
                'hcrc_ok': hcrc_ok,
                'dcrc_ok': dcrc_ok,
                'data': track_data,
            })

    def list_contents(self):
        dt = self.header.get('disk_type', 0)
        dt_name = self.DISK_TYPES.get(dt, 'Unknown')
        mode = self.header.get('compression_mode', 0)
        mode_name = self.MODE_NAMES.get(mode, f'Unknown({mode})')
        unpk = self.header.get('unpacked_size', 0)
        low = self.header.get('lowtrack', 0)
        high = self.header.get('hightrack', 0)
        n_tracks = len(self.tracks)
        label = f"Disk image ({dt_name}, {n_tracks} tracks, mode {mode_name})"
        return [ArchiveEntry(
            name=label,
            is_dir=False,
            size=unpk or 901120,
            compressed_size=self.header.get('packed_size', 0),
            modified=None,
        )]

    def extract(self, members=None, dest='.', progress_cb=None):
        os.makedirs(dest, exist_ok=True)
        base = os.path.basename(self.path)
        out_name = os.path.splitext(base)[0] + '.adf'
        out_path = os.path.join(dest, out_name)
        total = len(self.tracks)
        with open(out_path, 'wb') as f:
            written = 0
            for i, trk in enumerate(self.tracks):
                num = trk['number']
                pklen2 = trk['pklen2']
                unpklen = trk['unpklen']
                cmode = trk['cmode']
                flags = trk['flags']
                if ((num == 80 and unpklen < 2048) or
                    num == 0xFFFF or
                    (num == 0 and unpklen == 1024)):
                    if progress_cb:
                        progress_cb(i + 1, total, f"Skipping special track {num}")
                    continue
                if unpklen <= 2048:
                    if progress_cb:
                        progress_cb(i + 1, total, f"Skipping small track {num}")
                    continue
                raw_data = trk['data']
                try:
                    unpacked = self._unpack_track(raw_data, pklen2, unpklen, cmode, flags)
                except Exception as e:
                    logger.warning(f"DMS: track {num} unpack failed: {e}")
                    raise RuntimeError(f"DMS extract failed at track {num}: {e}")
                f.write(unpacked)
                written += 1
                if progress_cb:
                    progress_cb(i + 1, total, f"Extracting track {num}")
        if progress_cb:
            progress_cb(total, total, f"Extracted to {out_name}")

    def _unpack_track(self, data, pklen2, unpklen, cmode, flags):
        if cmode == 0:
            result = data[:unpklen]
        elif cmode == 1:
            result = self._unpack_rle(data, unpklen)
        elif cmode == 2:
            b2 = self._unpack_quick(data, pklen2)
            result = self._unpack_rle(b2, unpklen)
        elif cmode == 3:
            b2 = self._unpack_medium(data, pklen2)
            result = self._unpack_rle(b2, unpklen)
        elif cmode == 4:
            b2 = self._unpack_deep(data, pklen2)
            result = self._unpack_rle(b2, unpklen)
        elif cmode == 5:
            b2 = self._unpack_heavy(data, pklen2, flags & 7)
            if flags & 4:
                if len(b2) < unpklen:
                    b2 = b2 + b'\x00' * (unpklen - len(b2))
                result = self._unpack_rle(b2, unpklen)
            else:
                result = b2
        elif cmode == 6:
            b2 = self._unpack_heavy(data, pklen2, flags | 8)
            if flags & 4:
                if len(b2) < unpklen:
                    b2 = b2 + b'\x00' * (unpklen - len(b2))
                result = self._unpack_rle(b2, unpklen)
            else:
                result = b2
        else:
            if shutil.which('xdms'):
                return self._unpack_via_xdms(data, pklen2, unpklen, cmode, flags)
            raise RuntimeError(
                f"DMS mode {cmode} ({self.MODE_NAMES.get(cmode, '?')}) "
                f"not natively supported; install xdms tool"
            )
        if not (flags & 1):
            self._reinit_decrunchers()
        return result

    def _unpack_via_xdms(self, data, pklen2, unpklen, cmode, flags):
        import struct
        th = struct.pack('>HHHHHHBB',
            0x5452, 0, 0, len(data), pklen2, unpklen,
            flags, cmode)
        hcrc = self._crc16(th)
        th += struct.pack('>HHH', 0, 0, hcrc)
        block = th + data
        import tempfile
        tf = tempfile.NamedTemporaryFile(suffix='.dms', delete=False)
        try:
            tf.write(b'DMS!' + b' PRO' + b'\x00' * 44 + struct.pack('>H', 0))
            tf.write(block)
            tf.close()
            result = subprocess.run(
                ['xdms', 'u', tf.name, '-q'],
                capture_output=True, text=True, timeout=30
            )
            if result.returncode != 0:
                raise RuntimeError(f"xdms failed: {result.stderr.strip()}")
            adf_path = os.path.splitext(tf.name)[0] + '.adf'
            if os.path.exists(adf_path):
                with open(adf_path, 'rb') as af:
                    return af.read()
            raise RuntimeError("xdms produced no output")
        finally:
            os.unlink(tf.name)
            adf_path2 = os.path.splitext(tf.name)[0] + '.adf'
            if os.path.exists(adf_path2):
                os.unlink(adf_path2)

    def test(self, progress_cb=None):
        ok = True
        if not self._hdr_crc_ok:
            logger.warning("DMS: global header CRC mismatch")
            ok = False
        total = len(self.tracks)
        for i, trk in enumerate(self.tracks):
            if not trk['hcrc_ok']:
                logger.warning(f"DMS: track {trk['number']} header CRC mismatch")
                ok = False
            if not trk['dcrc_ok']:
                logger.warning(f"DMS: track {trk['number']} data CRC mismatch")
                ok = False
            try:
                unpacked = self._unpack_track(trk['data'], trk['pklen2'],
                                              trk['unpklen'], trk['cmode'],
                                              trk['flags'])
                if self._checksum(unpacked) != trk['usum']:
                    logger.warning(f"DMS: track {trk['number']} checksum mismatch")
                    ok = False
            except Exception as e:
                logger.warning(f"DMS: track {trk['number']} unpack error: {e}")
                ok = False
            if progress_cb:
                status = "OK" if ok else "FAIL"
                progress_cb(i + 1, total, f"Track {trk['number']}: {status}")
        if progress_cb:
            progress_cb(total, total, "Test complete" if ok else "Test FAILED")
        return ok

    @staticmethod
    def create(output_path, files, arcname_cb=None, progress_cb=None,
               options=None, parallel=False):
        import struct
        import time
        opts = options or ArchiveOptions()
        logger.info(f"DmsArchive.create: output={output_path}, files={len(files)}")

        if len(files) != 1:
            raise RuntimeError("DMS creation requires exactly one ADF file")

        src = files[0]
        if not os.path.exists(src):
            raise RuntimeError(f"Source file not found: {src}")
        with open(src, 'rb') as f:
            adf_data = f.read()

        track_size = 5632
        if len(adf_data) % 11264 == 0:
            track_size = 11264
        elif len(adf_data) % 5632 != 0:
            track_size = len(adf_data) // ((len(adf_data) + 5631) // 5632)

        n_tracks = (len(adf_data) + track_size - 1) // track_size
        lowtrack = 0
        hightrack = n_tracks - 1
        cmode = opts.compression_level
        if cmode > 1:
            cmode = 1

        geninfo = 0x80
        if n_tracks > 80:
            geninfo |= 0x10

        date_val = int(time.time())
        total_unpk = len(adf_data)

        track_entries = []
        total_pk = 0
        for i in range(n_tracks):
            chunk = adf_data[i * track_size:(i + 1) * track_size]
            unpklen = len(chunk)
            if cmode == 0:
                pk_data = chunk
                pklen1 = unpklen
                pklen2 = unpklen
                flags = 1
            elif cmode == 1:
                pk_data = DmsArchive._pack_rle(chunk)
                pklen1 = len(pk_data)
                pklen2 = 0
                flags = 0
            else:
                pk_data = chunk
                pklen1 = unpklen
                pklen2 = unpklen
                flags = 1
            usum = DmsArchive._checksum(chunk)
            dcrc = DmsArchive._crc16(pk_data)
            track_entries.append((i, pklen1, pklen2, unpklen, flags, cmode, usum, dcrc, pk_data))
            total_pk += pklen1

        hdr_body = b''
        hdr_body += struct.pack('>I', geninfo)       # [08-11]: Infobits (LONGWORD)
        hdr_body += struct.pack('>I', date_val)      # [12-15]: Date (LONGWORD)
        hdr_body += struct.pack('>H', lowtrack)      # [16-17]: Low track (WORD)
        hdr_body += struct.pack('>H', hightrack)     # [18-19]: High track (WORD)
        hdr_body += struct.pack('>I', total_pk)      # [20-23]: Packed size (LONGWORD)
        hdr_body += struct.pack('>I', total_unpk)    # [24-27]: Unpacked size (LONGWORD)
        hdr_body += struct.pack('>H', 0x0103)        # [28-29]: OS_Version (WORD)
        hdr_body += struct.pack('>H', 0)             # [30-31]: OS_REVISION (WORD)
        hdr_body += struct.pack('>H', 0)             # [32-33]: MachineCPU (WORD)
        hdr_body += struct.pack('>H', 0)             # [34-35]: CPUCopro (WORD)
        hdr_body += struct.pack('>H', 0)             # [36-37]: MachineType (WORD)
        hdr_body += struct.pack('>H', 0)             # [38-39]: DisketteType2 (WORD)
        hdr_body += struct.pack('>H', 0)             # [40-41]: CPUmhz (WORD)
        hdr_body += struct.pack('>I', 0)             # [42-45]: Timecreate (LONGWORD)
        hdr_body += struct.pack('>H', 0x0103)        # [46-47]: VersionCreator (WORD)
        hdr_body += struct.pack('>H', 0x0103)        # [48-49]: VersionNeeded (WORD)
        hdr_body += struct.pack('>H', 0)             # [50-51]: DisketteType (WORD)
        hdr_body += struct.pack('>H', cmode)         # [52-53]: CompressionMode (WORD)

        hdr_crc = DmsArchive._crc16(b' PRO' + hdr_body)

        with open(output_path, 'wb') as f:
            f.write(b'DMS!')
            f.write(b' PRO')
            f.write(hdr_body)
            f.write(struct.pack('>H', hdr_crc))

            for i, pklen1, pklen2, unpklen, flags, cmode_trk, usum, dcrc, pk_data in track_entries:
                th = struct.pack('>HHHHHHBB',
                    0x5452, i, 0, pklen1, pklen2, unpklen,
                    flags, cmode_trk)
                th += struct.pack('>HH', usum, dcrc)
                th_crc = DmsArchive._crc16(th)
                th += struct.pack('>H', th_crc)
                f.write(th)
                f.write(pk_data)
                if progress_cb:
                    progress_cb(i + 1, n_tracks, f"Writing track {i}")

        logger.info(f"DmsArchive.create done: {n_tracks} tracks, mode {cmode}")
        if progress_cb:
            progress_cb(n_tracks, n_tracks, "Created")


ARCHIVE_CLASSES['dms'] = DmsArchive


def create_archive(output_path, files, arcname_cb=None, progress_cb=None, password=None, options=None, parallel=False):
    if os.path.exists(output_path):
        logger.debug(f"Removing existing output file: {output_path}")
        os.remove(output_path)

    opts = options or ArchiveOptions()
    if password and not opts.password:
        opts.password = password
    path_lower = output_path.lower()

    logger.info(f"create_archive: output={output_path}, files={len(files)}, password={bool(opts.password)}")
    for i, fp in enumerate(files):
        logger.debug(f"  file[{i}]: {fp!r}, exists={os.path.exists(fp)}")

    if not files:
        logger.info("Empty file list — creating empty zip")
        import zipfile
        with zipfile.ZipFile(output_path, 'w', zipfile.ZIP_STORED) as _zf:
            pass
        return

    zip_aliases = ('.zip', '.cbz', '.jar', '.war', '.ear', '.apk', '.aab', '.ipa',
                   '.xpi', '.crx', '.odt', '.ods', '.odp', '.odg', '.odf',
                   '.docx', '.docm', '.dotx', '.dotm',
                   '.xlsx', '.xlsm', '.xltx', '.xltm',
                   '.pptx', '.ppsm', '.ppsx', '.potx', '.potm', '.ppam',
                   '.sldx', '.thmx', '.epub')
    if path_lower.endswith(zip_aliases):
        logger.info("Dispatch: ZipArchive.create")
        return ZipArchive.create(output_path, files, arcname_cb, progress_cb, opts, parallel=parallel)

    is_tar = any(path_lower.endswith(e) for e in
                 ['.tar', '.tar.gz', '.tgz', '.tar.bz2', '.tbz2', '.tbz',
                  '.tar.xz', '.txz'])
    if is_tar:
        compression = ''
        if '.gz' in path_lower or '.tgz' in path_lower:
            compression = 'gz'
        elif '.bz2' in path_lower or '.tbz' in path_lower:
            compression = 'bz2'
        elif '.xz' in path_lower or '.txz' in path_lower:
            compression = 'xz'
        logger.info(f"Dispatch: TarArchive.create (compression={compression})")
        return TarArchive.create(output_path, files, arcname_cb, compression, progress_cb, opts, parallel=parallel)

    if path_lower.endswith('.7z') or path_lower.endswith('.cb7'):
        logger.info("Dispatch: SevenZipArchive.create")
        return SevenZipArchive.create(output_path, files, arcname_cb, progress_cb, opts, parallel=parallel)

    if path_lower.endswith('.rar') or path_lower.endswith('.cbr'):
        logger.info("Dispatch: RarArchive.create")
        return RarArchive.create(output_path, files, arcname_cb, progress_cb, opts)

    is_single = path_lower.endswith(('.gz', '.bz2', '.xz', '.lzma', '.dz'))
    if is_single:
        logger.info("Dispatch: GzipOnlyArchive.create_single")
        return GzipOnlyArchive.create_single(output_path, files, arcname_cb, progress_cb, opts)

    if path_lower.endswith('.z'):
        logger.info("Dispatch: CompressArchive.create")
        return CompressArchive.create(output_path, files, arcname_cb, progress_cb, opts)

    if path_lower.endswith('.lz'):
        logger.info("Dispatch: LzipArchive.create")
        return LzipArchive.create(output_path, files, arcname_cb, progress_cb, opts)

    if path_lower.endswith('.deb'):
        logger.info("Dispatch: DebArchive.create")
        return DebArchive.create(output_path, files, arcname_cb, progress_cb, opts)

    if path_lower.endswith('.rpm'):
        logger.info("Dispatch: RpmArchive.create")
        return RpmArchive.create(output_path, files, arcname_cb, progress_cb, opts)

    if path_lower.endswith('.cpio'):
        logger.info("Dispatch: native cpio creation (via find+cpio)")
        tmpdir = tempfile.mkdtemp()
        try:
            total = len(files)
            if parallel:
                from damm import parallel_stage_files
                parallel_stage_files(files, tmpdir, arcname_cb, progress_cb)
            else:
                for i, fpath in enumerate(files):
                    arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                    dest = os.path.join(tmpdir, arcname)
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    if os.path.isdir(fpath):
                        shutil.copytree(fpath, dest, dirs_exist_ok=True)
                    else:
                        shutil.copy2(fpath, dest)
                if progress_cb:
                    progress_cb(total, total, "Creating archive...")
            with open(output_path, 'wb') as f_out:
                proc = subprocess.Popen(
                    'find . -print0 | cpio -0 -o -H newc -v',
                    shell=True, cwd=tmpdir, stdout=f_out, stderr=subprocess.PIPE,
                )
                import re as _re
                _block_re = _re.compile(r'^\d+\s+blocks?$')
                for line in proc.stderr:
                    decoded = line.decode(errors='replace').strip()
                    if decoded and not _block_re.match(decoded) and not decoded.startswith('cpio:') and decoded != '.':
                        if progress_cb:
                            progress_cb(total, total, f"Adding: {decoded}")
                proc.wait()
                if proc.returncode != 0:
                    raise RuntimeError(f"cpio create failed (rc={proc.returncode})")
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        if progress_cb:
            progress_cb(1, 1, "Compressed")
        return

    if path_lower.endswith('.tar.zst'):
        logger.info("Dispatch: TarZstArchive.create")
        return TarZstArchive.create(output_path, files, arcname_cb, progress_cb, opts, parallel=parallel)

    wim_exts = ('.wim', '.swm', '.esd')
    if path_lower.endswith(wim_exts):
        logger.info("Dispatch: WimArchive.create")
        return WimArchive.create(output_path, files, arcname_cb, progress_cb, opts, parallel=parallel)

    squashfs_exts = ('.squashfs', '.sqsh', '.img.squashfs')
    if path_lower.endswith(squashfs_exts):
        logger.info("Dispatch: SquashfsArchive.create")
        return SquashfsArchive.create(output_path, files, arcname_cb, progress_cb, opts)

    if path_lower.endswith('.iso'):
        logger.info("Dispatch: IsoArchive.create")
        return IsoArchive.create(output_path, files, arcname_cb, progress_cb, opts)

    if path_lower.endswith('.zoo'):
        logger.info("Dispatch: ZooArchive.create")
        return ZooArchive.create(output_path, files, arcname_cb, progress_cb, opts, parallel=parallel)

    lzh_exts = ('.lzh', '.lha')
    if path_lower.endswith(lzh_exts):
        logger.info("Dispatch: LzhArchive.create")
        return LzhArchive.create(output_path, files, arcname_cb, progress_cb, opts, parallel=parallel)

    if path_lower.endswith('.dms'):
        logger.info("Dispatch: DmsArchive.create")
        return DmsArchive.create(output_path, files, arcname_cb, progress_cb, opts, parallel=parallel)

    if HAS_PATOOL:
        logger.info("Dispatch: PatoolArchive.create (via patoolib)")
        import patoolib
        tmpdir = tempfile.mkdtemp()
        try:
            if parallel:
                from damm import parallel_stage_files
                staging = parallel_stage_files(files, tmpdir, arcname_cb, progress_cb)
            else:
                staging = []
                for i, fpath in enumerate(files):
                    arcname = arcname_cb(fpath) if arcname_cb else os.path.basename(fpath)
                    dest = os.path.join(tmpdir, arcname)
                    if os.path.isdir(fpath):
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        shutil.copytree(fpath, dest, dirs_exist_ok=True)
                    else:
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        shutil.copy2(fpath, dest)
                    staging.append(dest)
                    if progress_cb:
                        progress_cb(i + 1, len(files), f"Staging: {arcname}")
            patoolib.create_archive(output_path, staging)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        return

    raise ValueError(f"Cannot create archive: {output_path}")


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Universal archive manager")
    sub = parser.add_subparsers(dest="command")

    p_extract = sub.add_parser("extract", help="Extract an archive")
    p_extract.add_argument("archive", help="Path to archive file")
    p_extract.add_argument("-o", "--output", default=".",
                           help="Output directory (default: current dir)")
    p_extract.add_argument("--password", help="Decryption password")

    p_list = sub.add_parser("list", help="List archive contents")
    p_list.add_argument("archive", help="Path to archive file")
    p_list.add_argument("--password", help="Decryption password")

    p_create = sub.add_parser("create", help="Create an archive")
    p_create.add_argument("output", help="Output archive path")
    p_create.add_argument("files", nargs="+", help="Files/dirs to add")
    p_create.add_argument("--password", help="Encryption password")

    args = parser.parse_args()

    if args.command == "extract":
        arc = get_archive_for_path(args.archive, password=args.password)
        arc.open()
        arc.extract(dest=args.output)
        arc.close()
        print(f"Extracted to {args.output}")

    elif args.command == "list":
        arc = get_archive_for_path(args.archive, password=args.password)
        arc.open()
        for entry in arc.list_contents():
            flag = "D" if entry.is_dir else " "
            print(f"{flag} {entry.size:>12}  {entry.name}")
        arc.close()

    elif args.command == "create":
        create_archive(args.output, args.files, password=args.password)
        print(f"Created {args.output}")

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
