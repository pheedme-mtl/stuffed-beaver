# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the Windows build of Stuffed Beaver.

Run inside the MSYS2 MINGW64 shell (so $MINGW_PREFIX points at the GTK stack):

    pyinstaller --noconfirm --clean stuffedbeaver-win.spec

Produces dist/StuffedBeaver/StuffedBeaver.exe plus the bundled GTK runtime,
7-Zip and data. Unlike the Linux build, nothing here can be pruned: Windows has
no system GTK, so the whole runtime must travel with the app.
"""

import glob
import os

from PyInstaller.building.datastruct import Tree
from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

block_cipher = None

datas = []
binaries = []
hiddenimports = []

mingw = os.environ.get('MINGW_PREFIX')
if not mingw:
    raise SystemExit(
        "MINGW_PREFIX is not set. Run this spec from the MSYS2 MINGW64 shell, "
        "e.g. C:\\msys64\\mingw64.exe or 'msys2 -mingw64 -defterm -no-start'."
    )

mingw_bin = os.path.join(mingw, 'bin')
mingw_lib = os.path.join(mingw, 'lib')
mingw_share = os.path.join(mingw, 'share')


def _tree_datas(src, prefix):
    """Tree() yields (dest, src, typecode); Analysis expects (src, target_dir)."""
    return [(path, os.path.dirname(dest)) for dest, path, _kind in Tree(src, prefix=prefix)]

# ---------------------------------------------------------------------------
# GTK3 runtime DLLs from the MSYS2 MINGW64 tree.
# ---------------------------------------------------------------------------
for dll in glob.glob(os.path.join(mingw_bin, '*.dll')):
    binaries.append((dll, '.'))

# 7-Zip (p7zip) used for 7z/wim/iso/dmg and as the RAR/DEB fallback.
for exe_name in ('7z.exe', '7z.dll', '7zxa.dll', '7z-lang.txt'):
    p = os.path.join(mingw_bin, exe_name)
    if os.path.isfile(p):
        binaries.append((p, '.'))

# ---------------------------------------------------------------------------
# gdk-pixbuf image loaders + loader cache.
# ---------------------------------------------------------------------------
for dll in glob.glob(os.path.join(mingw_lib, 'gdk-pixbuf-2.0', '*', 'loaders', '*.dll')):
    binaries.append((dll, os.path.relpath(os.path.dirname(dll), mingw_lib)))
for cache in glob.glob(os.path.join(mingw_lib, 'gdk-pixbuf-2.0', '*', 'loaders.cache')):
    datas.append((cache, os.path.relpath(os.path.dirname(cache), mingw_lib)))

# ---------------------------------------------------------------------------
# GLib compiled schemas (needed for GtkSettings, GtkFileChooser, etc.).
# ---------------------------------------------------------------------------
for schema in glob.glob(os.path.join(mingw_share, 'glib-2.0', 'schemas', '*.compiled')):
    datas.append((schema, 'share/glib-2.0/schemas'))

# ---------------------------------------------------------------------------
# Icon themes + GTK theme. The UI uses named icons (Adwaita/hicolor).
# ---------------------------------------------------------------------------
for theme in ('Adwaita', 'hicolor'):
    src = os.path.join(mingw_share, 'icons', theme)
    if os.path.isdir(src):
        datas += _tree_datas(src, prefix=os.path.join('share', 'icons', theme))

themes_src = os.path.join(mingw_share, 'themes')
if os.path.isdir(themes_src):
    datas += _tree_datas(themes_src, prefix='share/themes')

# ---------------------------------------------------------------------------
# Python bindings (gi/PyGObject + optional third-party modules).
# ---------------------------------------------------------------------------
_d, _b, _h = collect_all('gi')
datas += _d
binaries += _b
hiddenimports += _h

# Optional conditional imports in the app (no fusepy on Windows: no mounting).
for _pkg in ('rarfile', 'patool', 'pyunpack', 'ncompress', 'pycdlib'):
    try:
        _d, _b, _h = collect_all(_pkg)
        datas += _d
        binaries += _b
        hiddenimports += _h
    except Exception:
        pass

for _mod in ('rarfile', 'patoolib', 'patoolib.programs', 'Crypto', 'Cryptodome'):
    try:
        hiddenimports += collect_submodules(_mod)
    except Exception:
        pass

try:
    datas += copy_metadata('pycryptodome')
    datas += copy_metadata('patool')
except Exception:
    pass

# App icon + bundled data
datas += [('data/stuffed-beaver.svg', 'data')]

a = Analysis(
    ['arcman.py'],
    pathex=['.'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=['packaging/windows/runtime_hook_windows.py'],
    excludes=['tkinter', 'PyQt5', 'PyQt6', 'PySide2', 'PySide6', 'matplotlib',
              'fusepy'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='StuffedBeaver',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='data/stuffed-beaver.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='StuffedBeaver',
)
