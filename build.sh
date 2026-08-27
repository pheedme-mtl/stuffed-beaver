#!/usr/bin/env bash
#
# Stuffed Beaver build script.
#
# Produces two .deb packages in dist/:
#   stuffedbeaver_<version>_all.deb   - classic Python package
#   stuffedbeaver_<version>_amd64.deb - PyInstaller compiled binary
#
set -euo pipefail

# Reproducible builds: default to 0755 dirs / 0644 files regardless of umask.
umask 022

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; CYAN='\033[0;36m'; NC='\033[0m'
info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
err()   { echo -e "${RED}[ERR]${NC} $1"; }
section() { echo -e "\n${CYAN}━━━ $1 ━━━${NC}"; }

# ---- version -------------------------------------------------------------
VERSION="$(python3 -c 'import version; print(version.VERSION)')"
PKG="stuffedbeaver"
ARCH_ALL="all"
ARCH_BIN="amd64"
DIST_DIR="dist"
WORK_DIR="work"

# ---- file lists ----------------------------------------------------------
APP_MODULES="arcman.py archiver.py archivesearch.py archivemount.py batchconvert.py damm.py deps.py formats.py progress.py version.py"
SHIPPABLE_TOOLS="rar.exe unrar rar zoo fiz"   # optional: copied from bin/ if present

cleanup_work() {
    rm -rf "$WORK_DIR"
}

make_doc_dir() {
    local root="$1"
    local doc_dir="$root/usr/share/doc/${PKG}"
    mkdir -p "$doc_dir"
    cp packaging/copyright "$doc_dir/copyright"
    cp LICENSE "$doc_dir/LICENSE"
    [ -f CHANGELOG.md ] && gzip -9nc CHANGELOG.md > "$doc_dir/changelog.gz"
    [ -f packaging/debian-changelog ] && \
        gzip -9nc packaging/debian-changelog > "$doc_dir/changelog.Debian.gz"
    printf '%s\n' \
        'This package was assembled directly with dpkg-deb.' \
        'Licensed under the GNU General Public License v3 or later;' \
        'the full text is in /usr/share/common-licenses/GPL-3.' \
        > "$doc_dir/README.Debian"
}

install_common() {
    local root="$1"
    local icon="$root/usr/share/icons/hicolor/scalable/apps"
    local appdir="$root/usr/share/applications"
    mkdir -p "$icon" "$appdir"
    cp data/stuffed-beaver.svg "$icon/stuffed-beaver.svg"
    cp data/stuffed-beaver.desktop "$appdir/"
    # fallback icon for non-icon-theme desktops
    mkdir -p "$root/usr/share/pixmaps"
    cp data/stuffed-beaver.svg "$root/usr/share/pixmaps/stuffed-beaver.svg"
    # man page (installed for /usr/bin/stuffed-beaver in both packages)
    mkdir -p "$root/usr/share/man/man1"
    gzip -9nc packaging/stuffed-beaver.1 > "$root/usr/share/man/man1/stuffed-beaver.1.gz"
}

install_control() {
    local root="$1"
    local src="${2:-packaging/classic/DEBIAN}"
    local ctl="$root/DEBIAN"
    mkdir -p "$ctl"
    cp -r "$src"/* "$ctl/"
    chmod 755 "$ctl"/postinst 2>/dev/null || true
    chmod 755 "$ctl"/prerm 2>/dev/null || true
    sed -i "s/__VERSION__/${VERSION}/" "$ctl/control"
}

install_cli_tools() {
    local root="$1"
    local tdir="$root/usr/lib/${PKG}/bin"
    local copied=0
    if [ -d "bin" ]; then
        mkdir -p "$tdir"
        for t in $SHIPPABLE_TOOLS; do
            if [ -f "bin/$t" ] || [ -L "bin/$t" ]; then
                cp -P "bin/$t" "$tdir/"
                chmod 755 "$tdir/$t" 2>/dev/null || true
                # the symlink (rar) resolves to the target which we strip below
                if [ -f "$tdir/$t" ]; then
                    strip --strip-unneeded "$tdir/$t" 2>/dev/null || true
                fi
                copied=$((copied + 1))
            fi
        done
    fi
    return 0
}

normalize_perms() {
    local root="$1"
    # DEB payload files should be 0644, dirs 0755; re-apply exec bits after.
    find "$root" -type d -exec chmod 755 {} +
    find "$root" -type f -exec chmod 644 {} +
    chmod 755 "$root/DEBIAN/postinst" 2>/dev/null || true
    chmod 755 "$root/usr/bin/stuffed-beaver" 2>/dev/null || true
    chmod 755 "$root/usr/lib/${PKG}/stuffed-beaver" 2>/dev/null || true
    chmod 755 "$root/usr/lib/${PKG}/bin"/* 2>/dev/null || true
}

# ==========================================================================
section "Classic Python package (.deb)"
# --------------------------------------------------------------------------
CLASSIC_ROOT="${WORK_DIR}/classic"
rm -rf "$CLASSIC_ROOT"
mkdir -p "$CLASSIC_ROOT/usr/bin" "$CLASSIC_ROOT/usr/lib/${PKG}"

install_common "$CLASSIC_ROOT"
install_control "$CLASSIC_ROOT" "packaging/classic/DEBIAN"
install_cli_tools "$CLASSIC_ROOT"

for m in $APP_MODULES; do
    [ -f "$m" ] && cp "$m" "$CLASSIC_ROOT/usr/lib/${PKG}/"
done
install -m 755 packaging/classic/stuffed-beaver "$CLASSIC_ROOT/usr/bin/stuffed-beaver"
make_doc_dir "$CLASSIC_ROOT"
normalize_perms "$CLASSIC_ROOT"

# Installed-Size is auto-estimated from the tree
INSTALLED_SIZE="$(du -sk "$CLASSIC_ROOT" | cut -f1)"
sed -i "s/^Installed-Size:.*/Installed-Size: ${INSTALLED_SIZE}/" "$CLASSIC_ROOT/DEBIAN/control"

mkdir -p "$DIST_DIR"
CLASSIC_DEB="${DIST_DIR}/${PKG}_${VERSION}_${ARCH_ALL}.deb"
rm -f "$CLASSIC_DEB"
dpkg-deb --build --root-owner-group "$CLASSIC_ROOT" "$CLASSIC_DEB" >/dev/null
info "Built: $CLASSIC_DEB"

# ==========================================================================
section "PyInstaller binary"
# --------------------------------------------------------------------------
PYI_VENV="${VENV_DIR:-venv}"
if [ ! -x "$PYI_VENV/bin/pyinstaller" ]; then
    warn "PyInstaller not found in $PYI_VENV. Installing into venv..."
    "$PYI_VENV/bin/python" -m pip install --quiet pyinstaller
fi

"$PYI_VENV/bin/pyinstaller" --noconfirm --clean stuffedbeaver.spec >/dev/null 2>&1 || \
    "$PYI_VENV/bin/pyinstaller" --noconfirm --clean stuffedbeaver.spec
info "PyInstaller build complete: dist/stuffed-beaver/"

# ==========================================================================
section "PyInstaller .deb"
# --------------------------------------------------------------------------
PYI_ROOT="${WORK_DIR}/pyinstaller"
rm -rf "$PYI_ROOT"
mkdir -p "$PYI_ROOT/usr/bin" "$PYI_ROOT/usr/lib/${PKG}"

install_common "$PYI_ROOT"
install_control "$PYI_ROOT" "packaging/pyinstaller/DEBIAN"
install_cli_tools "$PYI_ROOT"

# compiled binary + its _internal runtime land in /usr/lib/stuffedbeaver/,
# wrapper in /usr/bin
cp -r "dist/stuffed-beaver/." "$PYI_ROOT/usr/lib/${PKG}/"
chmod 755 "$PYI_ROOT/usr/lib/${PKG}/stuffed-beaver"

# shared objects only need read/execute, and stripping shrinks the package
find "$PYI_ROOT/usr/lib/${PKG}/_internal" -name '*.so' \
    -exec chmod 644 {} + -exec strip --strip-unneeded {} + 2>/dev/null || true

cat > "$PYI_ROOT/usr/bin/stuffed-beaver" <<EOF
#!/bin/sh
export PATH="/usr/lib/${PKG}/bin:\$PATH"
export RAR_BIN="/usr/lib/${PKG}/bin/rar"
exec /usr/lib/${PKG}/stuffed-beaver "\$@"
EOF
chmod 755 "$PYI_ROOT/usr/bin/stuffed-beaver"
make_doc_dir "$PYI_ROOT"

# Document the bundled-libraries exception so lintian reports stay meaningful.
mkdir -p "$PYI_ROOT/usr/share/lintian/overrides"
cp packaging/lintian-overrides "$PYI_ROOT/usr/share/lintian/overrides/stuffedbeaver"
normalize_perms "$PYI_ROOT"

INSTALLED_SIZE="$(du -sk "$PYI_ROOT" | cut -f1)"
sed -i "s/^Installed-Size:.*/Installed-Size: ${INSTALLED_SIZE}/" "$PYI_ROOT/DEBIAN/control"

BIN_DEB="${DIST_DIR}/${PKG}_${VERSION}_${ARCH_BIN}.deb"
rm -f "$BIN_DEB"
dpkg-deb --build --root-owner-group "$PYI_ROOT" "$BIN_DEB" >/dev/null
info "Built: $BIN_DEB"

# ==========================================================================
cleanup_work
section "Done"
info "Packages produced:"
ls -lh "$DIST_DIR"/*.deb
