#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

VENV_DIR="${SCRIPT_DIR}/venv"
BIN_DIR="${SCRIPT_DIR}/bin"

if [ ! -d "$VENV_DIR" ]; then
    echo "[ERROR] Virtual environment not found!"
    echo "        Run ./setup.sh first."
    exit 1
fi

source "${VENV_DIR}/bin/activate"

export GI_TYPELIB_PATH="${GI_TYPELIB_PATH:-}"
export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}"
export PATH="${BIN_DIR}:$PATH"
export RAR_BIN="${BIN_DIR}/rar"

exec python3 arcman.py "$@"
