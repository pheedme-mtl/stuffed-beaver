# Publishing Checklist — From Script to Shipped Python App

A reusable, project-agnostic playbook for taking a Python program from a
loose script to a published, packaged, multi-platform release. Derived from
the Stuffed Beaver packaging work; generalize as needed.

---

## Phase 0 — Repo & code hygiene (do first)
- [ ] **Single source of truth for version** — `version.py` (`VERSION`, optionally
      `VERSION_NAME`) referenced by `pyproject.toml`, build scripts, and `debian/changelog`.
- [ ] `pyproject.toml` with: name, version, description, `license`, `requires-python`,
      `authors`, `classifiers`, and `project.urls` (`Homepage`, `Bug_Reports`).
- [ ] `LICENSE` file present (full text, e.g. GPL-3.0). For bundled third-party
      binaries, add a `packaging/copyright` (DEP-5) listing each component's license.
- [ ] `.gitignore` covers: `build/`, `dist/`, `*.deb`, `*.buildinfo`, `*.changes`,
      `venv/`, `__pycache__/`, `*.py[cod]`, downloaded CLI tools (`bin/`), test
      fixtures (`*.adf`, big archives), `debug_*.py`, editor/OS junk.
- [ ] `.gitattributes` for line endings: `*.bat`/`*.nsi` → `eol=crlf`; `*.py`/`*.sh`/
      `*.md`/`*.spec` → `eol=lf`.
- [ ] **No secrets, keys, or binaries committed** — `git ls-files` should show only text.
- [ ] `README.md`: features, install, build-from-source, license.
- [ ] `CHANGELOG.md`: keep a top "next version" section; fill it as you merge fixes.
- [ ] Optional: `CONTRIBUTING.md`, `SECURITY.md`.

## Phase 1 — Dependencies & reproducible local run
- [ ] Pinned Python deps (in `pyproject` or `requirements.txt`).
- [ ] `setup.sh`: create venv, install Python deps, install system packages, and
      provide a **build-from-source fallback** for any tool with no distro package
      (record the exact `CFLAGS`/`make` incantation).
- [ ] `run.sh`: activate venv, prepend any bundled `bin/` to `PATH`, launch entry point.
- [ ] Verify: `./setup.sh && ./run.sh` launches cleanly from a fresh checkout.

## Phase 2 — Compile, lint, test (run BEFORE any build)
- [ ] **Syntax:** `python -m py_compile $(git ls-files '*.py')` (or `python -m compileall .`).
- [ ] **Lint:** `ruff` / `flake8` / `pylint` — wire into a `make lint` / CI step.
- [ ] **Unit tests:** `pytest` for pure logic and backend handlers; keep `test_*.py`
      and add a runner (`pytest` in CI).
- [ ] **Functional smoke test:** for every feature you advertise, exercise it for real
      (e.g. create → list → extract a sample file per format). Keep a tiny fixture set
      (`ARK_formatstest/`) but gitignore large binaries.
- [ ] **Backend tool contract:** for each external CLI a feature needs, confirm it is
      either (a) bundled, (b) in `Depends`/`Recommends`, or (c) auto-installed with a
      *working* fallback — and that a **clear error is raised if it's missing** (never
      silently proceed). Verify the tool's actual CLI flag syntax (see Lessons).

## Phase 3 — Linux packaging
### Classic (Python/source) package
- [ ] `debian/` source layout: `control`, `rules` (`%: dh $@`), `changelog`,
      `source/format` (`3.0 (native)` or `quilt`), `<pkg>.install`, `<pkg>.manpages`,
      `<pkg>.docs`, maintainer `postinst`, `copyright`.
- [ ] `debian/source/options` with `-I` excludes so the source tarball omits
      `dist/`, `build/`, `*.deb`, `venv/`, fixtures (dpkg-source does **not** read
      `.gitignore`).
- [ ] Build: `dpkg-buildpackage -S` (or `dpkg-source -b .` for a quick check).
- [ ] `lintian` on the `.dsc`/`.changes` — fix warnings/errors.

### PyInstaller binary package
- [ ] `*.spec` collecting `gi` typelibs, `hiddenimports`, `datas`; prune GTK/GStreamer
      bloat; bundle any required shared CLI tools.
- [ ] `build.sh` produces both `_all` (classic) and `_amd64` (PyInstaller) `.deb`.
- [ ] Wrapper in `/usr/bin` sets `PATH` to the bundled `bin/` so the app finds tools.

## Phase 4 — Windows packaging
- [ ] PyInstaller spec (win) built on MSYS2 MINGW64 (provides GTK3 runtime).
- [ ] NSIS installer script → `Setup.exe`; also ship a portable `_win64.zip`.
- [ ] Document format limitations (e.g. no FUSE mount, DEB install on Windows).

## Phase 5 — Distribution channels (pick what fits)
- [ ] **GitHub Releases** — binaries attached to a tagged release (simplest, no infra).
- [ ] **Debian/Ubuntu PPA** — upload a *source* package (`debuild -S` → `dput`).
      Vendor any unpackaged sources (e.g. `zoo`) into `debian/` because PPA builders
      have **no network**.
- [ ] **PyPI** — only after restructuring into an installable package (`[tool.setuptools]`
      `packages`/`py-modules` + console `entry_points`); then `twine upload`.
- [ ] **AppImage / Flatpak / Snap** — for universal Linux binaries (Flatpak = most work,
      AppImage = quickest from a PyInstaller bundle).

## Phase 6 — Pre-publish gate ("does it actually run?")
- [ ] Install the produced `.deb` in a **clean VM/container**, launch, and exercise each
      claimed feature.
- [ ] Confirm every external CLI dependency resolves (bundled / packaged / auto-installed).
- [ ] Verify `Homepage`/`Bug_Reports` URLs resolve to the **real repo** (not placeholder
      domains).
- [ ] Re-run Phase 2 checks on the exact release commit.

## Phase 7 — Publish & announce
- [ ] Bump version in `version.py`, `pyproject.toml`, `debian/changelog`.
- [ ] `git commit`, `git tag vX.Y.Z`, `git push --tags`.
- [ ] GitHub Release with notes + attached artifacts.
- [ ] Refresh PPA / PyPI as applicable.

---

## Reusable command cheatsheet
```sh
# syntax / tests
python -m py_compile $(git ls-files '*.py')
python -m compileall .
pytest
ruff check .

# debian source package (no debhelper needed just to validate)
dpkg-source -b .                       # builds ../<pkg>_<ver>.tar.xz + .dsc
lintian ../<pkg>_<ver>.dsc

# full binary + source build (needs debhelper/devscripts)
dpkg-buildpackage -us -uc -S          # source-only upload tarball
debuild -S -sa                        # PPA upload

# pyinstaller
pyinstaller --noconfirm --clean stuffedbeaver.spec

# git + github
git remote add origin <url>
gh auth login && gh auth setup-git
git push -u origin main
gh release create vX.Y.Z -t "..." --notes-file NOTES.md dist/*.deb dist/*.exe
```

## Lessons learned (so future sessions don't repeat them)
1. **Bundling + PATH beats apt for niche CLI tools.** For `zoo` (no distro package),
   ship the binary in the deb and have the launcher prepend its dir to `PATH`.
   `ensure_tool()` must **not** report success when it installed nothing.
2. **Check the tool's real CLI syntax.** `zoo x archive -o` reads `-o` as a *filename
   pattern* ("No files matched"); the correct overwrite form is the attached modifier
   `zoo xO archive`. Always reproduce a failure with the actual binary before "fixing".
3. **dpkg-source ignores `.gitignore`.** Without `debian/source/options` `-I` excludes,
   the uploaded source tarball balloons with `dist/`, `*.deb`, etc.
4. **PPA builders are offline.** A runtime "download + compile" fallback won't work
   there — vendor the source tarball into `debian/` instead.
5. **PyInstaller pruning matters.** Generic `gi` hooks pull in all of GStreamer/icon
   themes; prune to keep the bundle lean.

## To-do template for future AI sessions
- Given "publish project X": run Phase 0–2, **report gaps** before building.
- When a feature is "broken on the installed version": reproduce with the real tool,
  fix BOTH the packaged-binary path (bundling/PATH) AND the runtime code path, then add
  a test that creates→lists→extracts.
- Never declare a release done until the produced package is installed and run in a
  clean environment and the advertised features actually work there.
- Keep the version string in one place; bump it as the LAST step before tagging.
