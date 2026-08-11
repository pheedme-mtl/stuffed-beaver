#!/usr/bin/env python3
"""Create ~100MB test archives for every supported format."""
import os, sys, tempfile, shutil, logging, traceback

logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from archiver import create_archive, HAS_PATOOL

OUTDIR = "/home/pheedme/archive-manager/ARK_formatstest"
SRC_SIZE = 100 * 1024 * 1024

def make_source_data(tmpdir):
    """Create source files totalling ~100MB."""
    n_files = 50
    per_file = SRC_SIZE // n_files
    paths = []
    for i in range(n_files):
        name = f"file_{i:03d}.bin"
        path = os.path.join(tmpdir, name)
        with open(path, 'wb') as f:
            remaining = per_file
            while remaining > 0:
                chunk = min(remaining, 1024 * 1024)
                f.write(b'\x00' * chunk)
                remaining -= chunk
        subdir = os.path.join(tmpdir, f"subdir_{i % 5}")
        os.makedirs(subdir, exist_ok=True)
        link = os.path.join(subdir, name)
        if not os.path.exists(link):
            os.link(path, link)
        paths.append(path)
    return paths

def arcname_cb(fpath):
    return os.path.basename(fpath)

FORMATS = [
    ('.zip',  'TestZIP.zip'),
    ('.rar',  'TestRAR.rar'),
    ('.7z',   'Test7Z.7z'),
    ('.tar',  'TestTAR.tar'),
    ('.tar.gz', 'TestTARGZ.tar.gz'),
    ('.tar.bz2', 'TestTARBZ2.tar.bz2'),
    ('.tar.xz', 'TestTARXZ.tar.xz'),
    ('.tar.zst', 'TestTARZST.tar.zst'),
    ('.gz',   'TestGZ.gz'),
    ('.bz2',  'TestBZ2.bz2'),
    ('.xz',   'TestXZ.xz'),
    ('.lzma', 'TestLZMA.lzma'),
    ('.lz',   'TestLZ.lz'),
    ('.cab',  'TestCAB.cab'),
    ('.arj',  'TestARJ.arj'),
    ('.lzh',  'TestLZH.lzh'),
    ('.zoo',  'TestZOO.zoo'),
    ('.arc',  'TestARC.arc'),
    ('.ace',  'TestACE.ace'),
    ('.cpio', 'TestCPIO.cpio'),
    ('.rpm',  'TestRPM.rpm'),
    ('.deb',  'TestDEB.deb'),
    ('.iso',  'TestISO.iso'),
    ('.chm',  'TestCHM.chm'),
    ('.dms',  'TestDMS.dms'),
    ('.shar', 'TestSHAR.shar'),
    ('.uue',  'TestUUE.uue'),
    ('.dz',   'TestDZ.dz'),
    ('.Z',    'TestZ.Z'),
    ('.wim',  'TestWIM.wim'),
    ('.squashfs', 'TestSQUASHFS.squashfs'),
]

def main():
    src_tmp = tempfile.mkdtemp(prefix="ark_src_")
    try:
        print(f"Generating {SRC_SIZE // (1024*1024)}MB of test data in {src_tmp} ...")
        source_files = make_source_data(src_tmp)
        print(f"  Created {len(source_files)} source files")

        failures = []
        for ext, filename in FORMATS:
            out_path = os.path.join(OUTDIR, filename)
            if os.path.exists(out_path):
                os.remove(out_path)

            label = f"{filename:30s}"
            sys.stdout.write(f"  Creating {label} ... ")
            sys.stdout.flush()
            try:
                create_archive(out_path, source_files, arcname_cb=arcname_cb)
                size = os.path.getsize(out_path)
                size_mb = size / (1024 * 1024)
                sys.stdout.write(f"OK  ({size_mb:.1f} MB)\n")
            except Exception as e:
                msg = f"{type(e).__name__}: {e}"
                sys.stdout.write(f"FAIL - {msg}\n")
                failures.append((filename, msg))
                if os.path.exists(out_path):
                    try: os.remove(out_path)
                    except: pass
    finally:
        shutil.rmtree(src_tmp, ignore_errors=True)

    print(f"\n{'='*60}")
    print(f"RESULTS: {len(FORMATS) - len(failures)}/{len(FORMATS)} succeeded")
    if failures:
        print(f"\nFAILURES ({len(failures)}):")
        for name, reason in failures:
            print(f"  - {name}: {reason}")
    else:
        print("All formats created successfully!")
    return 0 if not failures else 1

if __name__ == "__main__":
    sys.exit(main())
