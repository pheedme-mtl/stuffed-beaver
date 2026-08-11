#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

VENV_DIR="${SCRIPT_DIR}/venv"
PYTHON="${PYTHON:-python3}"
BIN_DIR="${SCRIPT_DIR}/bin"
RAR_VERSION="723"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
NC='\033[0m'

info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
err()   { echo -e "${RED}[ERR]${NC} $1"; }
section() { echo -e "\n${CYAN}━━━ $1 ━━━${NC}"; }

cleanup() {
    local rc=$?
    if [ $rc -ne 0 ]; then
        err "Setup failed (exit code $rc). See errors above."
    fi
}
trap cleanup EXIT

section "Python"
info "Checking Python version..."
PYVER=$($PYTHON -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
PYMAJ=$($PYTHON -c 'import sys; print(sys.version_info.major)')
PYMIN=$($PYTHON -c 'import sys; print(sys.version_info.minor)')
if [ "$PYMAJ" -lt 3 ] || { [ "$PYMAJ" -eq 3 ] && [ "$PYMIN" -lt 8 ]; }; then
    err "Python 3.8+ required (found $PYVER)"
    exit 1
fi
info "Python $PYVER OK"

section "Virtual Environment"
info "Creating virtual environment..."
if [ -d "$VENV_DIR" ]; then
    warn "Re-creating existing venv..."
    rm -rf "$VENV_DIR"
fi
$PYTHON -m venv --system-site-packages "$VENV_DIR"
source "${VENV_DIR}/bin/activate"

info "Upgrading pip..."
pip install --upgrade pip wheel setuptools --quiet

info "Installing Python dependencies..."
pip install \
    patool \
    rarfile \
    pyunpack \
    pylzma \
    pycryptodome \
    ncompress \
    fusepy \
    --quiet

section "GTK Toolkit"
check_gtk() {
    "$PYTHON" -c "
import gi
try:
    gi.require_version('Gtk', '2.0')
    from gi.repository import Gtk
    print('yes')
except:
    try:
        gi.require_version('Gtk', '3.0')
        from gi.repository import Gtk
        print('gtk3')
    except:
        print('no')
" 2>/dev/null
}
PYTHON_GTK_OK=$(check_gtk)

if [ "$PYTHON_GTK_OK" = "yes" ]; then
    info "GTK2 found via GObject introspection"
elif [ "$PYTHON_GTK_OK" = "gtk3" ]; then
    info "GTK3 found via GObject introspection (GTK2-compatible)"
else
    if command -v sudo &>/dev/null; then
        warn "No GTK found. Installing..."
        sudo apt-get install -y gir1.2-gtk-3.0 2>/dev/null && \
            info "GTK3 installed" || \
            err "Failed to install GTK. Try: sudo apt-get install gir1.2-gtk-3.0"
    else
        warn "No GTK found. Install: gir1.2-gtk-3.0"
    fi
fi

section "Archive CLI Tools"
APT_PKGS="cabextract lzip lzop arj nomarch lha lcab arc unzip bzip2 xz-utils p7zip-full p7zip-rar"
if command -v sudo &>/dev/null; then
    info "Installing archive tools via apt..."
    sudo apt-get update -qq 2>/dev/null || true
    for pkg in rar unrar $APT_PKGS; do
        if apt-cache show "$pkg" &>/dev/null 2>&1; then
            sudo apt-get install -y "$pkg" 2>&1 | tail -1 || true
        else
            warn "Package '$pkg' not available in current repos"
        fi
    done
else
    warn "No sudo. Attempting local rar download..."
fi

if ! command -v rar &>/dev/null; then
    info "rar CLI not found. Attempting direct download from rarlab.com..."
    mkdir -p "$BIN_DIR"
    RAR_TAR="${BIN_DIR}/rarlinux-x64-${RAR_VERSION}.tar.gz"
    RAR_URL="https://www.rarlab.com/rar/rarlinux-x64-${RAR_VERSION}.tar.gz"

    if [ ! -f "$RAR_TAR" ]; then
        if command -v wget &>/dev/null; then
            wget -q --show-progress "$RAR_URL" -O "$RAR_TAR" 2>&1 || true
        elif command -v curl &>/dev/null; then
            curl -sL "$RAR_URL" -o "$RAR_TAR" 2>&1 || true
        fi
    fi

    if [ -f "$RAR_TAR" ] && [ -s "$RAR_TAR" ]; then
        info "Extracting rar CLI..."
        tar -xzf "$RAR_TAR" -C "$BIN_DIR" 2>/dev/null || true
                if [ -f "${BIN_DIR}/rar/rar" ]; then
                    install -m 755 "${BIN_DIR}/rar/rar" "${BIN_DIR}/rar.exe" 2>/dev/null || true
                    install -m 755 "${BIN_DIR}/rar/unrar" "${BIN_DIR}/unrar" 2>/dev/null || true
                    rm -rf "${BIN_DIR}/rar"
                    ln -sf "rar.exe" "${BIN_DIR}/rar" 2>/dev/null || true
                    export PATH="${BIN_DIR}:$PATH"
                    info "rar CLI installed locally in bin/"
                fi
    else
        warn "Could not download rar CLI. RAR creation will use fallback methods."
    fi
fi

section "ZOO Archiver"
if ! command -v zoo &>/dev/null; then
    info "zoo CLI not found. Building from source (github.com/troglobit/zoo)..."
    mkdir -p "$BIN_DIR"
    ZOO_TAR="${BIN_DIR}/zoo210.tar.gz"
    ZOO_SRC="${BIN_DIR}/zoo-src"
    ZOO_URL="https://github.com/troglobit/zoo/releases/download/v2.10/zoo210.tar.gz"
    ZOO_CFLAGS="-c -O2 -DGENERIC -DANSI_HDRS -DNO_STDIO_FN -DSTDARG -DANSI_PROTO"

    if [ ! -f "$ZOO_TAR" ]; then
        if command -v wget &>/dev/null; then
            wget -q --show-progress "$ZOO_URL" -O "$ZOO_TAR" 2>&1 || true
        elif command -v curl &>/dev/null; then
            curl -sL "$ZOO_URL" -o "$ZOO_TAR" 2>&1 || true
        fi
    fi

    if [ -f "$ZOO_TAR" ] && [ -s "$ZOO_TAR" ]; then
        rm -rf "$ZOO_SRC" && mkdir -p "$ZOO_SRC"
        tar -xzf "$ZOO_TAR" -C "$ZOO_SRC" 2>/dev/null
        if [ -f "${ZOO_SRC}/makefile" ]; then
            # strip hardcoded /usr/include/ deps (multiarch-incompatible)
            sed -i '/^[a-z]*\.o: \/usr\/include\//d' "${ZOO_SRC}/makefile"
            (cd "$ZOO_SRC" && make -f makefile \
                CFLAGS="$ZOO_CFLAGS" \
                EXTRA="-DBIG_MEM -DNDEBUG" \
                zoo fiz) 2>&1 || true
            if [ -f "${ZOO_SRC}/zoo" ]; then
                install -m 755 "${ZOO_SRC}/zoo"   "${BIN_DIR}/zoo"   2>/dev/null
                install -m 755 "${ZOO_SRC}/fiz"   "${BIN_DIR}/fiz"   2>/dev/null || true
                info "zoo CLI built and installed in bin/"
            else
                warn "zoo build failed – missing compiler? Try: sudo apt-get install build-essential"
            fi
        fi
        rm -rf "$ZOO_SRC"
    else
        warn "Could not download zoo source. ZOO format will be unavailable."
    fi
else
    info "zoo CLI already installed ($(command -v zoo))"
fi

# Ensure local bin is in PATH for the rest of setup
export PATH="${BIN_DIR}:$PATH"

section "Tool Verification"
ARCHIVE_TOOLS="rar unrar 7z cabextract lzip lzop arj nomarch lcab arc unzip bzip2 xz lzma zoo fiz"
for tool in $ARCHIVE_TOOLS; do
    if command -v "$tool" &>/dev/null; then
        info "  Found: $tool ($(command -v "$tool"))"
    else
        warn "  Not found: $tool"
    fi
done

# Link local binaries into venv
if [ -f "${BIN_DIR}/rar.exe" ]; then
    ln -sf "${BIN_DIR}/rar.exe" "${VENV_DIR}/bin/rar" 2>/dev/null || true
    ln -sf "${BIN_DIR}/unrar" "${VENV_DIR}/bin/unrar" 2>/dev/null || true
fi
if [ -f "${BIN_DIR}/zoo" ]; then
    ln -sf "${BIN_DIR}/zoo" "${VENV_DIR}/bin/zoo" 2>/dev/null || true
    ln -sf "${BIN_DIR}/fiz" "${VENV_DIR}/bin/fiz" 2>/dev/null || true
fi

section "Complete"
info "Setup complete!"
info "Run ./run.sh to start the Archive Manager"
