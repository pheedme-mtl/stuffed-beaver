#!/usr/bin/env bash
# Build the Windows bundle + NSIS installer for Stuffed Beaver from Linux by
# driving the MSYS2 MINGW64 toolchain inside a WINE prefix.
#
# Why WINE: PyInstaller cannot cross-compile, so we run the real Windows
# Python/GTK toolchain under Wine. Note that the MSYS2/Cygwin shell runtime
# is broken under Wine (child spawns die with "Bad address"/exit 126), so we
# must NOT run inside the Cygwin shell -- every Windows tool is invoked
# directly as `wine C:\...\tool.exe`, and the loader cache/schema paths are
# fixed up from the host side.
#
# Host requirements:
#   - wine (wine64), 7z (p7zip-full), makensis (nsis)
#   - a bootstrap prefix at ${WINEPREFIX:-~/.wine-sb} with the MSYS2 MINGW64
#     tree extracted to C:\msys64\mingw64: the GTK3 runtime, python.exe,
#     PyInstaller + pip deps (rarfile/patool/pyunpack/pycdlib) and the
#     gdk-pixbuf/GLib command-line tools. ncompress must have been built to
#     ncompress.pyd under Wine (needs the mingw-w64-x86_64-gcc package and
#     the MINGW bin dir on the Windows PATH); if it is missing the build
#     still succeeds, just with .Z support degraded.
#
# Run from the project root:
#   bash build_windows_wine.sh
set -euo pipefail

cd "$(dirname "$0")"

APP_VERSION="$(python3 -c 'import version; print(version.VERSION)')"

export WINEPREFIX="${WINEPREFIX:-$HOME/.wine-sb}"
export WINEDEBUG="${WINEDEBUG:--all}"
export DISPLAY="${DISPLAY:-:10.0}"
WINE="${WINE:-wine}"

WIN_MSYS='C:\msys64'
WIN_MINGW="$WIN_MSYS\\mingw64"
MINGW_PREFIX='C:/msys64/mingw64'
MINGW_UNIX="$WINEPREFIX/drive_c/msys64/mingw64"

echo "==> WINE prefix: $WINEPREFIX"

command -v "$WINE" >/dev/null || { echo "ERROR: wine not found" >&2; exit 1; }
command -v 7z >/dev/null || { echo "ERROR: 7z not found (install p7zip-full)" >&2; exit 1; }
command -v makensis >/dev/null || { echo "ERROR: makensis not found (install nsis)" >&2; exit 1; }
[ -d "$MINGW_UNIX/bin" ] || {
    echo "ERROR: $MINGW_UNIX not found. Bootstrap the MSYS2 MINGW64 tree first." >&2
    exit 1
}

# 1) Make sure the MINGW bin dir sits on the Windows PATH (stored in the
#    registry) so child processes such as cc1plus.exe can resolve their DLLs.
echo "==> Ensuring MINGW bin is on the Windows PATH"
CUR="$("$WINE" reg query 'HKCU\Environment' /v Path 2>/dev/null | tr -d '\r' \
    | sed -n 's/^[[:space:]]*Path[[:space:]]*REG_SZ[[:space:]]*//p' | head -n1 || true)"
if [[ ";$CUR;" == *";$WIN_MINGW\\bin;"* ]]; then
    echo "    already present"
else
    NEW="$WIN_MINGW\\bin"
    [ -n "$CUR" ] && NEW="$NEW;$CUR"
    "$WINE" reg add 'HKCU\Environment' /v Path /t REG_SZ /d "$NEW" /f >/dev/null
fi

# 2) Regenerate the gdk-pixbuf loader cache: PyInstaller bundles it verbatim,
#    so it must match the DLLs that ship in the tree.
echo "==> Regenerating the gdk-pixbuf loader cache"
CACHE_FILE=$(ls "$MINGW_UNIX"/lib/gdk-pixbuf-2.0/*/loaders.cache 2>/dev/null | head -n1)
[ -n "$CACHE_FILE" ] || {
    echo "ERROR: no loaders.cache under $MINGW_UNIX/lib/gdk-pixbuf-2.0" >&2
    exit 1
}
"$WINE" "$WIN_MINGW\\bin\\gdk-pixbuf-query-loaders.exe" > "$CACHE_FILE"

# 3) Compile the GLib schemas (needed by GtkSettings/GtkFileChooser).
echo "==> Compiling GLib schemas"
"$WINE" "$WIN_MINGW\\bin\\glib-compile-schemas.exe" \
    "$WIN_MINGW\\share\\glib-2.0\\schemas"

# 4) Build with PyInstaller (onedir). The spec reads MINGW_PREFIX for the
#    GTK3 runtime paths; the Windows python.exe runs with the Unix cwd mapped
#    onto the Windows Z: drive.
echo "==> Building the bundle with PyInstaller"
rm -rf build dist/StuffedBeaver dist/StuffedBeaver-win64.zip dist/StuffedBeaver-Setup.exe
MINGW_PREFIX="$MINGW_PREFIX" \
    "$WINE" "$WIN_MINGW\\bin\\python.exe" -m PyInstaller --noconfirm --clean stuffedbeaver-win.spec

if [ ! -f "$MINGW_UNIX/lib/python3.14/site-packages/ncompress.pyd" ]; then
    echo "WARN: ncompress.pyd not found; .Z support will be degraded." >&2
fi

# 5) Copy the docs into the bundle (mirrors build_windows.sh).
echo "==> Copying docs into the bundle"
cp -f LICENSE "dist/StuffedBeaver/LICENSE.txt"
cp -f README.md "dist/StuffedBeaver/README.txt"
cp -f CHANGELOG.md "dist/StuffedBeaver/CHANGELOG.txt"

# 6) Zip bundle (host p7zip handles it natively).
echo "==> Creating the zip bundle"
( cd dist && 7z a -tzip -mx9 StuffedBeaver-win64.zip StuffedBeaver >/dev/null )

# 7) NSIS installer (host makensis).
echo "==> Creating the NSIS installer"
makensis -DAPP_VERSION="$APP_VERSION" packaging/windows/installer.nsi

echo
echo "==> Done"
ls -lh dist/StuffedBeaver-win64.zip dist/StuffedBeaver-Setup.exe
