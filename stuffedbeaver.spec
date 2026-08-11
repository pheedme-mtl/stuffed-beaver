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

# ---------------------------------------------------------------------------
# The app only uses Gtk/Gdk/Pango/GLib/GObject from gi, but the generic gi
# hooks pull in the entire GStreamer stack (plugins, codecs, audio backends)
# and the full system icon/theme sets. None of that is used at runtime, so we
# prune it here to keep the bundle lean. GTK falls back to the system Adwaita
# theme, hicolor icon theme and gdk-pixbuf loaders (/usr/share/themes,
# /usr/share/icons), which are guaranteed by libgtk-3-0 on Debian.
# ---------------------------------------------------------------------------

_GST_LIB_PREFIXES = (
    'liba52', 'libaa', 'libaom', 'libasound', 'libass', 'libasyncns',
    'libavc1394', 'libavcodec', 'libavfilter', 'libavformat', 'libavutil',
    'libblas', 'libbluray', 'libbs2b', 'libcaca', 'libcdda_interface',
    'libcdda_paranoia', 'libcdio', 'libchromaprint', 'libclutter-gst',
    'libcodec2', 'libdav1d', 'libdv', 'libdvdread', 'libflac', 'libflite',
    'libgfortran', 'libgme', 'libgsm', 'libgst', 'libgstreamer',
    'libiec61883', 'libjack', 'liblapack', 'liblilv', 'libmfx', 'libmp3lame',
    'libmpeg2', 'libmpg123', 'libmysofa', 'libnorm', 'libopencl',
    'libopencore', 'libopenjp2', 'libopenmpt', 'libpgm', 'libpocketsphinx',
    'libpostproc', 'libpulse', 'libquadmath', 'librabbitmq', 'libraw1394',
    'librom1394', 'librubberband', 'libsamplerate', 'libserd', 'libshine',
    'libshout', 'libsidplay', 'libslang', 'libsord', 'libsoxr', 'libspeex',
    'libsphinxbase', 'libsratom', 'libsrt-gnutls', 'libssh-gcrypt',
    'libswresample', 'libswscale', 'libtag', 'libtheora', 'libtwolame',
    'libudfread', 'libva', 'libvdpau', 'libvidstab', 'libvisual', 'libv4l2',
    'libv4lconvert', 'libvpx', 'libwavpack', 'libx264', 'libx265',
    'libxvidcore', 'libzimg', 'libzmq', 'libzvbi',
)


def _is_bundle_bloat(dest):
    d = dest.replace('\\', '/').lower()
    if d.startswith(('gst_plugins/', 'share/icons/', 'share/themes/',
                     'share/gstreamer-1.0/')):
        return True
    base = d.rsplit('/', 1)[-1]
    return base.startswith(_GST_LIB_PREFIXES)


a.datas = [x for x in a.datas if not _is_bundle_bloat(x[0])]
a.binaries = [x for x in a.binaries if not _is_bundle_bloat(x[0])]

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
