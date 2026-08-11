# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Stuffed Beaver.

Build with:
    pyinstaller --noconfirm --clean stuffedbeaver.spec
"""

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

block_cipher = None

datas = []
binaries = []
hiddenimports = []

# gi / PyGObject: bundle typelibs and the introspection bindings
_d, _b, _h = collect_all('gi')
datas += _d
binaries += _b
hiddenimports += _h

# Conditional third-party imports done via try/except in the app
for _pkg in ('rarfile', 'patool', 'pyunpack', 'ncompress', 'fusepy', 'pycdlib'):
    try:
        _d, _b, _h = collect_all(_pkg)
        datas += _d
        binaries += _b
        hiddenimports += _h
    except Exception:
        pass

# Module-level submodules that static analysis may miss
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

# App icon
datas += [('data/stuffed-beaver.svg', 'data')]

a = Analysis(
    ['arcman.py'],
    pathex=['.'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'PyQt5', 'PyQt6', 'PySide2', 'PySide6', 'matplotlib'],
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
    name='stuffed-beaver',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='data/stuffed-beaver.svg',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='stuffed-beaver',
)
