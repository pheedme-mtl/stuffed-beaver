"""PyInstaller runtime hook for the Windows build of Stuffed Beaver.

The MSYS2/Gvsbuild GTK runtime is bundled alongside the app. On Windows there
is no system GTK, so we must point GTK/GLib at the bundled files:

    GI_TYPELIB_PATH           -> _internal/gi/typelibs   (set by PyInstaller's gi hook)
    GDK_PIXBUF_MODULE_FILE    -> rewritten copy of the bundled gdk-pixbuf loader cache
    XDG_DATA_DIRS             -> _internal/share (glib schemas, Adwaita/hicolor icons)

The gdk-pixbuf loaders.cache built on the MSYS2 machine contains absolute paths
that do not exist on end-user machines, so we rewrite the loader directory to
the bundled location and write the result next to the bundle.
"""

import glob
import os
import sys

base = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(sys.argv[0])))
sep = ';' if os.name == 'nt' else ':'

_EXTRA_PATH = []


def _fix_pixbuf_cache():
    cache_globs = sorted(glob.glob(os.path.join(base, 'lib', 'gdk-pixbuf-2.0', '*', 'loaders.cache')))
    loader_globs = sorted(glob.glob(os.path.join(base, 'lib', 'gdk-pixbuf-2.0', '*', 'loaders', '*.dll')))
    if not cache_globs or not loader_globs:
        return None
    src = cache_globs[0]
    loader_dir = None
    with open(src, 'r', encoding='utf-8', errors='replace') as f:
        for line in f:
            line = line.strip()
            if line.lower().endswith('.dll') and 'loader' in line.lower():
                loader_dir = os.path.dirname(line)
                break
    new_dir = os.path.dirname(loader_globs[0]).replace('\\', '/')
    if loader_dir is not None:
        with open(src, 'rb') as f:
            data = f.read()
        data = data.replace(loader_dir.encode(), new_dir.encode())
        out = os.path.join(base, 'gdk-pixbuf-loaders.cache')
        with open(out, 'wb') as f:
            f.write(data)
        return out
    return src


def _bundled_tool_dir(name):
    for root in (base, os.path.dirname(base)):
        if os.path.isfile(os.path.join(root, name)):
            return root
    return None


cache = _fix_pixbuf_cache()
if cache and not os.environ.get('GDK_PIXBUF_MODULE_FILE'):
    os.environ['GDK_PIXBUF_MODULE_FILE'] = cache

for tool in ('7z.exe',):
    dir_ = _bundled_tool_dir(tool)
    if dir_ and dir_ not in _EXTRA_PATH:
        _EXTRA_PATH.append(dir_)

if _EXTRA_PATH:
    existing = os.environ.get('PATH', '')
    os.environ['PATH'] = sep.join(_EXTRA_PATH) + (sep + existing if existing else '')

data_dirs = []
for sub in ('share', os.path.join('share', 'glib-2.0', 'schemas')):
    p = os.path.join(base, sub)
    if os.path.isdir(p) and p not in data_dirs:
        data_dirs.append(p)
if data_dirs:
    existing = os.environ.get('XDG_DATA_DIRS', '')
    new = sep.join(data_dirs)
    os.environ['XDG_DATA_DIRS'] = (new + sep + existing) if existing else new
