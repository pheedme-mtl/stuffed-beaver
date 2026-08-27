# Changelog

All notable changes to Stuffed Beaver are documented here.

## 4.5.1 "Cobra Chicken" - 2026-08-26

### Fixed
- ZOO (.zoo) archives now work in the classic `.deb`: the `zoo` archiver is
  bundled and placed on `PATH` by the launcher, with a build-from-source
  fallback for source/venv installs.
- ZOO extraction actually extracts files (was a no-op due to a bad `zoo -o`
  flag; now uses the correct `zoo xO` invocation).
- `ZooArchive.open` surfaces a clear error instead of silently failing when
  the `zoo` tool is unavailable.

## 4.5 "Cobra Chicken" - 2026-08-11

### Added
- About dialog rewritten with a scrollable Credits section listing every
  archive backend, tool, and library used, with their creators.
- Packaging pipeline: `build.sh` produces both a classic Python `.deb`
  and a PyInstaller compiled `.deb`.
- Project metadata (`pyproject.toml`, `version.py`, `LICENSE`, `README`,
  `CHANGELOG`).

## 4.0 - 2026-07-19

### Added
- Two-stage cancel: first click cancels normally, a "Force Stop" button
  becomes available after a short delay for operations stuck in backend
  subprocesses.
- Force cancel support wired for extract, test, repair, commit, add,
  batch convert, and DEB install.
- Subprocess PID tracking so force cancel can SIGTERM 7z / rar / tar
  deletion workers immediately.
- Main-window progress revealer with slide in/out.

### Changed
- "Bulk Convert" renamed to "Batch Convert".
- Progress bars are created dynamically (max 2 concurrent) instead of
  being pre-allocated.

### Fixed
- ZOO archive creation stored absolute temp paths instead of relative
  names; now uses cwd + relpath.

## 3.0 - 2026-06-01

### Added
- DAMM parallel processing (parallel file staging and extraction).
- FUSE archive mount support.
- In-archive full-text search.

### Changed
- New standard/wizard operation modes.

## 2.0 - 2026-04-15

### Added
- Commit-based delete & recompress workflow.
- Archive comment editing (ZIP/CBZ).
- Detachable progress window.

## 1.0 - 2026-02-01

### Added
- Initial release with multi-format archive support.
