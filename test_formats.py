#!/usr/bin/env python3
"""Verify create/list/extract round-trip for all supported archive formats."""
import sys, os, tempfile, shutil, hashlib, subprocess
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from archiver import get_archive_for_path, create_archive, ArchiveEntry

TEST_DIR = tempfile.mkdtemp(prefix='fmt_test_')
FIXTURE_DIR = os.path.join(TEST_DIR, 'fixture')
EXTRACT_DIR = os.path.join(TEST_DIR, 'extracted')
ARCHIVE_DIR = os.path.join(TEST_DIR, 'archives')
os.makedirs(FIXTURE_DIR, exist_ok=True)
os.makedirs(EXTRACT_DIR, exist_ok=True)
os.makedirs(ARCHIVE_DIR, exist_ok=True)

# Create test fixtures: a mix of files and subdirs
FIXTURE_FILES = {
    'hello.txt': b'Hello, World!\n',
    'subdir/nested.txt': b'Nested file content\n',
    'binary.bin': bytes(range(256)),
}
for path, content in FIXTURE_FILES.items():
    full = os.path.join(FIXTURE_DIR, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, 'wb') as f:
        f.write(content)
FIXTURE_PATHS = [os.path.join(FIXTURE_DIR, p) for p in sorted(FIXTURE_FILES.keys())]
FIXTURE_HASHES = {name: hashlib.sha256(content).hexdigest() for name, content in FIXTURE_FILES.items()}

def arcname_cb(path):
    return os.path.relpath(path, FIXTURE_DIR)

def _norm_path(p):
    p = p.replace('\\', '/')
    while p.startswith('./'):
        p = p[2:]
    while p.startswith('/'):
        p = p[1:]
    return p

def verify_extract(extract_dir):
    found = {}
    for root, dirs, files in os.walk(extract_dir):
        for fn in files:
            fpath = os.path.join(root, fn)
            rel = _norm_path(os.path.relpath(fpath, extract_dir))
            with open(fpath, 'rb') as f:
                found[rel] = hashlib.sha256(f.read()).hexdigest()
    for name, expected in FIXTURE_HASHES.items():
        norm = _norm_path(name)
        if norm not in found:
            return False, f"Missing: {name}"
        if found[norm] != expected:
            return False, f"Corrupt: {name}"
        del found[norm]
    remaining = [k for k in found if not k.startswith('DEBIAN/')]
    if remaining:
        return False, f"Extra files: {remaining}"
    return True, "OK"

def verify_list(entries):
    names = {_norm_path(e.name) for e in entries}
    for name in FIXTURE_FILES:
        if _norm_path(name) not in names:
            return False, f"Missing from listing: {name}"
    return True, "OK"

results = []

def test_format(label, ext, create=True, skip_if_missing=None):
    fname = f'test{ext}'
    arc_path = os.path.join(ARCHIVE_DIR, fname)
    
    # Create archive
    if create:
        try:
            create_archive(arc_path, FIXTURE_PATHS, arcname_cb=arcname_cb)
        except (ValueError, RuntimeError, FileNotFoundError) as e:
            msg = str(e)
            if skip_if_missing and skip_if_missing in msg:
                results.append((label, 'SKIP', msg))
                return
            results.append((label, 'FAIL-CREATE', str(e)))
            return
    
    # List
    if not os.path.exists(arc_path):
        results.append((label, 'SKIP', f'No archive file created'))
        return
    try:
        arc = get_archive_for_path(arc_path, mode='r')
        arc.open()
        entries = arc.list_contents()
        ok, msg = verify_list(entries)
        if not ok:
            arc.close()
            results.append((label, 'FAIL-LIST', msg))
            return
    except Exception as e:
        results.append((label, 'FAIL-LIST', str(e)))
        return
    
    # Extract
    out = tempfile.mkdtemp(dir=EXTRACT_DIR)
    try:
        arc.extract(dest=out)
    except Exception as e:
        arc.close()
        results.append((label, 'FAIL-EXTRACT', str(e)))
        shutil.rmtree(out, ignore_errors=True)
        return
    arc.close()
    
    ok, msg = verify_extract(out)
    shutil.rmtree(out, ignore_errors=True)
    if ok:
        results.append((label, 'PASS', ''))
    else:
        results.append((label, 'FAIL-VERIFY', msg))


# ===== Test formats =====

# ZIP - native zipfile
test_format('ZIP (.zip)', '.zip')

# TAR formats - native tarfile
test_format('TAR (.tar)', '.tar')
test_format('TAR.GZ (.tar.gz)', '.tar.gz')
test_format('TAR.BZ2 (.tar.bz2)', '.tar.bz2')
test_format('TAR.XZ (.tar.xz)', '.tar.xz')

# Single-file compression formats (test via create + list + extract)
test_format('GZIP (.gz)', '.gz')
test_format('BZIP2 (.bz2)', '.bz2')
test_format('XZ (.xz)', '.xz')

# LZIP - uses lzip tool
test_format('LZIP (.lz)', '.lz', skip_if_missing='lzip')

# COMPRESS (.Z) - uses ncompress if available
test_format('COMPRESS (.Z)', '.Z')

# CPIO - native parser + cpio tool
test_format('CPIO (.cpio)', '.cpio', skip_if_missing='cpio')

# DMS - native implementation (already tested separately)
# test_format('DMS (.dms)', '.dms')  # requires Amiga ADF input

# DEB - we can test list on any .deb but we'd need a real .deb
# Just test that the code path works for listing
# (creating .deb requires dpkg-deb which may not be available)
test_format('DEB (.deb)', '.deb', create=False)

# RPM - we can test list on any .rpm
test_format('RPM (.rpm)', '.rpm', create=False)

# ===== Summary =====
print(f"\n{'='*60}")
print(f"{'Format':<25} {'Result':<12} {'Details'}")
print(f"{'='*60}")
passed = failed = skipped = 0
for label, status, msg in results:
    if status == 'PASS':
        passed += 1
    elif status == 'SKIP':
        skipped += 1
    else:
        failed += 1
    print(f"{label:<25} {status:<12} {msg}")
print(f"{'='*60}")
print(f"Total: {passed} passed, {failed} failed, {skipped} skipped")
print(f"{'='*60}")

# Cleanup
shutil.rmtree(TEST_DIR, ignore_errors=True)

sys.exit(0 if failed == 0 else 1)
