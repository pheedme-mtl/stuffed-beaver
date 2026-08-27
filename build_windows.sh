#!/usr/bin/env bash
# Build the Windows bundle + NSIS installer for Stuffed Beaver.
#
# Run from the project root inside an MSYS2 MINGW64 environment:
#   C:\msys64\mingw64.exe   (then: cd <project> && bash build_windows.sh)
# or simply double-click build_windows.bat, which launches this script.
set -euo pipefail

cd "$(dirname "$0")"

APP_VERSION="$(python3 -c 'import version; print(version.VERSION)')"

if [ -z "${MINGW_PREFIX:-}" ]; then
    echo "ERROR: MINGW_PREFIX is not set. This script must run inside an MSYS2 MINGW64 shell." >&2
    exit 1
fi

PKGS=(
    mingw-w64-x86_64-gtk3
    mingw-w64-x86_64-python
    mingw-w64-x86_64-python-pip
    mingw-w64-x86_64-python-gobject
    mingw-w64-x86_64-python-cairo
    mingw-w64-x86_64-python-pycryptodome
    mingw-w64-x86_64-7zip
    mingw-w64-x86_64-nsis
)
if ! command -v pyinstaller >/dev/null 2>&1; then
    PKGS+=(mingw-w64-x86_64-pyinstaller)
fi

echo "==> Installing / updating MSYS2 build dependencies"
pacman -Sy --needed --noconfirm "${PKGS[@]}"

echo "==> Installing pure-Python extras"
python -m pip install --quiet --upgrade rarfile patool pyunpack ncompress pycdlib

echo "==> Refreshing the gdk-pixbuf loader cache"
CACHE=$(echo "$MINGW_PREFIX"/lib/gdk-pixbuf-2.0/*/loaders.cache)
gdk-pixbuf-query-loaders > "$CACHE"

echo "==> Compiling GLib schemas (required by GTK on Windows)"
glib-compile-schemas "$MINGW_PREFIX/share/glib-2.0/schemas" || true

echo "==> Building with PyInstaller"
rm -rf build dist/StuffedBeaver dist/StuffedBeaver-win64.zip dist/StuffedBeaver-Setup.exe
pyinstaller --noconfirm --clean stuffedbeaver-win.spec

echo "==> Copying docs into the bundle"
cp -f LICENSE "dist/StuffedBeaver/LICENSE.txt"
cp -f README.md "dist/StuffedBeaver/README.txt"
cp -f CHANGELOG.md "dist/StuffedBeaver/CHANGELOG.txt"

echo "==> Creating the zip bundle"
( cd dist && 7z a -tzip StuffedBeaver-win64.zip StuffedBeaver )

echo "==> Creating the NSIS installer"
if command -v makensis >/dev/null 2>&1; then
    makensis -DAPP_VERSION="$APP_VERSION" packaging/windows/installer.nsi
else
    echo "WARN: makensis not found; skipping the NSIS installer."
fi

echo
echo "==> Done"
ls -lh dist/StuffedBeaver-win64.zip dist/StuffedBeaver-Setup.exe 2>/dev/null || true
