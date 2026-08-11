import os
import sys
import time
import logging
import tempfile
import shutil
import threading

logger = logging.getLogger(__name__)

HAS_FUSE = False
_FUSE = None
_Operations = object
_FUSE_ERROR = Exception
if sys.platform == 'win32':
    logger.info("Archive mounting (FUSE) is not supported on Windows")
else:
    try:
        import fuse as _fuse_mod
        _FUSE = _fuse_mod.FUSE
        _Operations = _fuse_mod.Operations
        _FUSE_ERROR = _fuse_mod.FuseOSError
        HAS_FUSE = True
    except ImportError:
        pass

_MOUNT_CACHE_SIZE = 50 * 1024 * 1024
_mounts = {}
_mounts_lock = threading.Lock()


class ArchiveFS(_Operations):
    def __init__(self, archive_path, password=None):
        self.archive_path = os.path.abspath(archive_path)
        self.password = password
        self._entries = {}
        self._dirs = set()
        self._cache = {}
        self._cache_size = 0
        self._cache_lock = threading.Lock()
        self._load_entries()

    def _load_entries(self):
        from archiver import get_archive_for_path
        arc = get_archive_for_path(self.archive_path, password=self.password)
        arc.open()
        entries = arc.list_contents()
        arc.close()
        for entry in entries:
            normalized = entry.name.rstrip('/')
            self._entries[normalized] = entry
            if entry.is_dir:
                self._dirs.add(normalized + '/')
            parts = normalized.split('/')
            for i in range(1, len(parts)):
                parent = '/'.join(parts[:i]) + '/'
                self._dirs.add(parent)
        self._dirs.add('')

    def _get_tree(self, prefix):
        items = {'.', '..'}
        p_s = prefix.rstrip('/')
        prefix_slash = p_s + '/' if p_s else ''
        for name in list(self._entries.keys()):
            if name == p_s:
                continue
            if prefix_slash:
                if name.startswith(prefix_slash):
                    rest = name[len(prefix_slash):]
                    child = rest.split('/')[0]
                    items.add(child.rstrip('/'))
            else:
                child = name.split('/')[0]
                items.add(child.rstrip('/'))
        for d in list(self._dirs):
            d_s = d.rstrip('/')
            if d_s == p_s:
                continue
            if prefix_slash:
                if d_s.startswith(prefix_slash):
                    rest = d_s[len(prefix_slash):]
                    child = rest.split('/')[0]
                    items.add(child.rstrip('/'))
            else:
                child = d_s.split('/')[0]
                items.add(child.rstrip('/'))
        return list(items)

    def readdir(self, path, fh):
        p = path.lstrip('/')
        return self._get_tree(p)

    def getattr(self, path, fh=None):
        p = path.lstrip('/').rstrip('/')
        now = time.time()
        uid = os.getuid()
        gid = os.getgid()
        if p in self._entries and not self._entries[p].is_dir:
            entry = self._entries[p]
            sz = entry.size or 0
            mtime = int(entry.modified) if isinstance(entry.modified, (int, float)) else now
            return {
                'st_mode': 0o444 | 0o100000,
                'st_nlink': 1,
                'st_size': sz,
                'st_ctime': mtime,
                'st_mtime': mtime,
                'st_atime': now,
                'st_uid': uid,
                'st_gid': gid,
            }
        if p == '' or p + '/' in self._dirs or p in self._dirs:
            return {
                'st_mode': 0o555 | 0o40000,
                'st_nlink': 2,
                'st_size': 4096,
                'st_ctime': now,
                'st_mtime': now,
                'st_atime': now,
                'st_uid': uid,
                'st_gid': gid,
            }
        logger.debug(f"getattr ENOENT: path={path!r}, p={p!r}")
        raise _FUSE_ERROR(2)

    def open(self, path, flags):
        p = path.lstrip('/')
        if p not in self._entries or self._entries[p].is_dir:
            raise _FUSE_ERROR(2)
        return 0

    def read(self, path, size, offset, fh):
        p = path.lstrip('/')
        if p not in self._entries:
            return b''
        with self._cache_lock:
            if p not in self._cache:
                self._extract_to_cache(p)
            data = self._cache.get(p, b'')
        return data[offset:offset + size]

    def _extract_to_cache(self, name):
        tmpdir = tempfile.mkdtemp()
        try:
            from archiver import get_archive_for_path
            arc = get_archive_for_path(self.archive_path, password=self.password)
            arc.open()
            arc.extract(members=[name], dest=tmpdir)
            arc.close()
            extracted = os.path.join(tmpdir, name)
            if os.path.isfile(extracted):
                with open(extracted, 'rb') as f:
                    data = f.read()
                while self._cache_size + len(data) > _MOUNT_CACHE_SIZE and self._cache:
                    oldest = next(iter(self._cache))
                    self._cache_size -= len(self._cache.pop(oldest))
                self._cache[name] = data
                self._cache_size += len(data)
        except Exception as e:
            logger.warning(f"mount extract failed for {name}: {e}")
            self._cache[name] = b''
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def release(self, path, fh):
        pass

    def flush(self, path, fh):
        pass

    def fsync(self, path, datasync, fh):
        pass

    def access(self, path, mode):
        p = path.lstrip('/')
        if p in self._entries or p == '' or p + '/' in self._dirs or p in self._dirs:
            return 0
        raise _FUSE_ERROR(2)

    def statfs(self, path):
        return {
            'f_bsize': 4096,
            'f_blocks': 0,
            'f_bfree': 0,
            'f_bavail': 0,
            'f_files': len(self._entries) + len(self._dirs),
            'f_ffree': 0,
        }


def mount_archive(archive_path, mount_point, password=None):
    if sys.platform == 'win32':
        raise RuntimeError(
            "Archive mounting is not available on Windows.\n"
            "Extract the archive to browse its contents instead."
        )
    if not HAS_FUSE:
        raise RuntimeError(
            "fusepy is required for archive mount.\n"
            "Install: pip install fusepy\n"
            "Or: sudo apt-get install python3-fusepy"
        )
    if not os.path.exists(archive_path):
        raise FileNotFoundError(f"Archive not found: {archive_path}")
    os.makedirs(mount_point, exist_ok=True)
    if os.path.isdir(mount_point) and os.listdir(mount_point):
        logger.warning(f"Mount point {mount_point} is not empty")
    fs = ArchiveFS(archive_path, password)
    fuse_thread = threading.Thread(
        target=lambda: _FUSE(fs, mount_point, foreground=True, nothreads=True, allow_other=False),
        daemon=True,
    )
    fuse_thread.start()
    with _mounts_lock:
        _mounts[mount_point] = {
            'archive': archive_path,
            'fs': fs,
            'thread': fuse_thread,
        }
    logger.info(f"Mounted {archive_path} at {mount_point}")
    return mount_point


def unmount_archive(mount_point):
    with _mounts_lock:
        if mount_point not in _mounts:
            logger.warning(f"Not a managed mount point: {mount_point}")
            return False
        del _mounts[mount_point]
    try:
        if shutil.which('fusermount'):
            import subprocess
            subprocess.run(['fusermount', '-u', mount_point], check=True, timeout=10)
        elif shutil.which('umount'):
            import subprocess
            subprocess.run(['umount', mount_point], check=True, timeout=10)
        else:
            logger.error("No unmount tool found (fusermount or umount)")
            return False
        logger.info(f"Unmounted {mount_point}")
        return True
    except Exception as e:
        logger.error(f"Unmount failed for {mount_point}: {e}")
        return False


def install_fusepy(progress_cb=None):
    if sys.platform == 'win32':
        raise RuntimeError(
            "Archive mounting is not available on Windows.\n"
            "Extract the archive to browse its contents instead."
        )
    if progress_cb:
        progress_cb("Installing fusepy...")
    from deps import ensure_tool
    if not ensure_tool('fusepy'):
        raise RuntimeError(
            "Failed to install fusepy.\n"
            "Try manually: pip install fusepy"
        )
    if progress_cb:
        progress_cb("Reloading module...")
    import importlib
    import sys
    for mod in list(sys.modules.keys()):
        if 'fuse' in mod:
            del sys.modules[mod]
    for _mod_name in ('fuse', 'fusepy'):
        try:
            _fuse_mod2 = __import__(_mod_name)
            global _FUSE, _Operations, _FUSE_ERROR, HAS_FUSE
            _FUSE = _fuse_mod2.FUSE
            _Operations = _fuse_mod2.Operations
            _FUSE_ERROR = _fuse_mod2.FuseOSError
            HAS_FUSE = True
            if progress_cb:
                progress_cb("fusepy installed and loaded")
            return True
        except ImportError:
            continue
    HAS_FUSE = False
    raise RuntimeError("fusepy still not loadable after install (tried fuse and fusepy)")


def cleanup_orphans():
    tmpdir = tempfile.gettempdir()
    count = 0
    for name in os.listdir(tmpdir):
        if name.startswith('stuffedbeaver_'):
            path = os.path.join(tmpdir, name)
            if os.path.isdir(path):
                try:
                    if shutil.which('fusermount'):
                        import subprocess
                        subprocess.run(
                            ['fusermount', '-u', path],
                            check=False, timeout=5,
                            capture_output=True,
                        )
                    shutil.rmtree(path, ignore_errors=True)
                    count += 1
                    logger.info(f"Cleaned up orphaned mount: {path}")
                except Exception as e:
                    logger.warning(f"Failed to clean up {path}: {e}")
    if count:
        logger.info(f"Cleaned up {count} orphaned mount point(s)")
    return count


def get_mount_for_archive(archive_path):
    archive_path = os.path.abspath(archive_path)
    with _mounts_lock:
        for mp, info in _mounts.items():
            if info['archive'] == archive_path:
                return mp
    return None


def get_active_mounts():
    with _mounts_lock:
        return dict(_mounts)


def unmount_all():
    with _mounts_lock:
        points = list(_mounts.keys())
    for mp in points:
        unmount_archive(mp)
