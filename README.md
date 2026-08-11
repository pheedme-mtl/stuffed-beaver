# Stuffed Beaver

Stuffed to the rim and dripping — a Linux Archive Manager by Hakim Industries.

Stuffed Beaver is a GTK3-based archive manager supporting **37+ archive
formats** (ZIP, 7Z, RAR, TAR, CPIO, ARJ, ZOO, LZIP, Zstandard, GZIP,
BZIP2, XZ, LZMA, Compress, ISO, SquashFS, WIM, DMS, DEB, RPM, and more)
with a commit-based workflow, parallel multi-core processing, FUSE
mounting, and in-archive full-text search.

## Features

- **Multi-format support** — create, extract, list, test, and repair
  archives across dozens of formats
- **Commit-based workflow** — queue adds and deletes, then commit once
- **DAMM** — Distributed Asynchronous Multi-core Manager parallelizes
  file staging and extraction across all your CPU cores
- **FUSE archive mount** — browse archives as virtual folders
- **In-archive full-text search** — 200+ text formats
- **Batch format conversion**
- **Per-file progress with ETA** and a detachable progress window
- **Standard & Wizard operation modes**
- **Memory & drive activity monitoring**

## Installation

### Debian / Ubuntu package

```sh
sudo apt install ./stuffedbeaver_4.5_amd64.deb
```

The classic `.deb` (`stuffedbeaver_4.5_all.deb`) installs the Python
source plus a launcher and requires `python3-gi` and `gir1.2-gtk-3.0`.
The binary `.deb` (`stuffedbeaver_4.5_amd64.deb`) ships a PyInstaller
compiled binary with bundled Python — nothing extra to install for
Python itself.

Missing archive tools (rar, zoo, etc.) are detected and auto-installed
by the app on first use, or can be installed with:

```sh
sudo apt install p7zip-full rar unrar lzip cabextract arj lha zstd xz-utils
```

### From source

```sh
./setup.sh       # creates a venv, installs Python deps and CLI tools
./run.sh         # launches the app
```

## Building the packages

```sh
./build.sh
```

This produces both `.deb` files in `dist/`:

- `stuffedbeaver_4.5_all.deb` — classic Python package
- `stuffedbeaver_4.5_amd64.deb` — PyInstaller compiled binary

## Windows

Stuffed Beaver also runs on Windows (x86-64) as a self-contained GTK3
application. The Windows build is created with PyInstaller on **MSYS2
MINGW64**, which provides the GTK3 runtime, and ships **7-Zip** (for
7z/WIM/ISO/DMG/RAR fallback) plus a Python stdlib backend, so the most
common formats work out of the box.

### Building the Windows bundle

1. Install [MSYS2](https://www.msys2.org/) (64-bit).
2. Double-click `build_windows.bat` from the project folder (or open the
   **MINGW64** shell and run `bash build_windows.sh`).

The script installs the MSYS2 packages (`gtk3`, `python`,
`python-gobject`, `p7zip`, `nsis`, …), runs PyInstaller with
`stuffedbeaver-win.spec`, and produces in `dist/`:

- `StuffedBeaver-win64.zip` — portable folder (extract and run
  `StuffedBeaver.exe`)
- `StuffedBeaver-Setup.exe` — NSIS installer (Start Menu shortcut,
  uninstaller)

### Windows format support

| Support                              | Formats |
| ------------------------------------ | ------- |
| Native (Python stdlib)               | ZIP, TAR/GZ/BZ2/XZ, GZIP, BZIP2, XZ/LZMA, DEB |
| Bundled 7-Zip                        | 7Z, CAB, WIM, ISO (read), DMG, MSI, VHD/VHDX, VDI, VMDK, QCOW2, XAR, NTFS, EXT, FAT, UDF, HFS, SWF, RAR (read) |
| Best effort (needs tool on PATH)     | ARJ, ZOO, CPIO, RPM, LZIP, Compress, SquashFS, DMS, ISO (create) |
| Unavailable on Windows               | FUSE archive mounting, DEB package installation |

ISO creation falls back to the pure-Python `pycdlib` module when no ISO
tool is installed. RAR creation needs a Windows `rar`/`unrar` build on
PATH.

## Credits

The interface is by **Hakim Industries**. The archive backends, tools,
and libraries are the work of their respective authors — see the
Credits section in the app's About dialog for the full list.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
