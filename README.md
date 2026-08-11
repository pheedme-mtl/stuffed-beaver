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

## Credits

The interface is by **Hakim Industries**. The archive backends, tools,
and libraries are the work of their respective authors — see the
Credits section in the app's About dialog for the full list.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
