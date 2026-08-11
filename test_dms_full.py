#!/usr/bin/env python3
"""Full end-to-end DMS test: extract and compare with xDMS for all modes."""
import sys, os, subprocess, tempfile, shutil
sys.path.insert(0, '/home/pheedme/archive-manager')
from archiver import DmsArchive

test_files = {
    '/tmp/test_C1_deep.dms': 'DEEP (mode 4)',
    '/tmp/test_C1_heavy1.dms': 'HEAVY1 (mode 5)',
    '/tmp/test_C1_heavy2.dms': 'HEAVY2 (mode 6)',
}

all_pass = True

for dms_path, label in test_files.items():
    print(f"\n=== Testing {label}: {os.path.basename(dms_path)} ===")
    
    # Get xDMS reference
    xwdir = tempfile.mkdtemp()
    subprocess.run(['/tmp/xdms_extracted/usr/bin/xdms', 'u', dms_path],
                   capture_output=True, cwd=xwdir)
    adf_name = os.path.splitext(os.path.basename(dms_path))[0] + '.adf'
    adf_path = os.path.join(xwdir, adf_name)
    with open(adf_path, 'rb') as f: xdms_data = f.read()
    os.unlink(adf_path); shutil.rmtree(xwdir)
    
    # Extract using Python archiver
    arc = DmsArchive(dms_path, 'rb')
    arc.open()
    
    # Extract all tracks
    outdir = tempfile.mkdtemp()
    arc.extract(dest=outdir)
    
    # Find output ADF
    out_adf = None
    for root, dirs, files in os.walk(outdir):
        for f in files:
            if f.endswith('.adf'):
                out_adf = os.path.join(root, f)
                break
        if out_adf: break
    
    if not out_adf:
        print(f"  FAIL: No output ADF produced")
        all_pass = False
        shutil.rmtree(outdir)
        continue
    
    with open(out_adf, 'rb') as f: py_data = f.read()
    shutil.rmtree(outdir)
    
    if py_data == xdms_data:
        print(f"  PASS: {len(py_data)} bytes match xDMS")
    else:
        fd = next((j for j in range(min(len(py_data), len(xdms_data))) 
                   if py_data[j] != xdms_data[j]), -1)
        print(f"  FAIL: {len(py_data)} bytes, first diff at byte {fd}")
        all_pass = False

print(f"\n{'='*40}")
print(f"ALL TESTS PASSED!" if all_pass else f"SOME TESTS FAILED!")
