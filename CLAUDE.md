# CLAUDE.md – notes for working on emutracker-web

emutracker-web is the web version of the Emu Tracker desktop app, for a Docker / Podman container
on a home server or NAS. It downloads emulators, launchers and tools from their official release
pages, keeps them up to date and archives old versions, in the browser.

**Plan:** `docs/roadmap.md` holds every agreed decision, the approved design and the build steps.
Read it before starting work, and tick items off there as they land.

**Emu Tracker** (`decimus476/emutracker`, usually checked out beside this one as
`../emutracker`) is the backend. This project's image is built on its released image and calls
its code (`emutracker.tracker`, imported as `T`) directly; its own CLAUDE.md explains that code.
A few parts of Emu Tracker's desktop app were **copied** here (see "Copied from Emu Tracker").
**Scope** is Emu Tracker's: an archival tool only (no BIOS / firmware / ROM handling, no emulator
setup).

## Layout

| Path | What it is |
|---|---|
| `src/emutracker_web/__init__.py` | `__version__`, the one place the version is set. |
| `src/emutracker_web/__main__.py` | `python3 -m emutracker_web`: checks the settings, starts Uvicorn. |
| `src/emutracker_web/settings.py` | Settings from the environment (`EMUTRACKER_WEB_*`, folders). |
| `src/emutracker_web/auth.py` | Sign-in: password check, sessions (`/config/web/sessions.json`), the wrong-password lock-out. |
| `src/emutracker_web/app.py` | `create_app()`: the FastAPI app, middleware (sign-in, origin check, security headers), routes. |
| `src/emutracker_web/templates/` | Jinja2 pages (`base.html` has the top bar). |
| `src/emutracker_web/static/` | CSS (light and dark through CSS variables), `app.js`, bundled `htmx.min.js` (2.0.11), Russo One + OFL, the logo. |
| `docker/` | `Dockerfile` (`FROM ghcr.io/decimus476/emutracker:<version>`), `entrypoint.sh`. |
| `requirements.txt`, `requirements-dev.txt` | Pinned packages for the image / for the tests. |
| `tests/` | `unittest` tests (`tests/_env.py` is imported first by every test module: throwaway folders and settings). |
| `.github/workflows/build.yml` | Tests, image build and smoke test on every push; a `v*` tag publishes the image. |

## Running and testing

- Tests: `python3 -m unittest discover -s tests` (needs `pip install -r requirements.txt -r
  requirements-dev.txt`, Python 3.11+). Offline, a few seconds, temporary folders. Run them before
  reporting a change, and add a test with a fix where one fits. Steps that use Emu Tracker's
  backend need its source: `EMUTRACKER_CORE_SRC=../emutracker/src` (CI checks out the version the
  Dockerfile pins).
- From source: `EMUTRACKER_WEB_PASSWORD=test EMUTRACKER_DATA=/tmp/x/data EMUTRACKER_CONFIG=/tmp/x/config
  PYTHONPATH=src:../emutracker/src python3 -m emutracker_web`, then open http://localhost:8476.
  Always use throwaway folders.
- Image: `podman build -f docker/Dockerfile -t emutracker-web .` then
  `podman run --rm -p 8476:8476 -e EMUTRACKER_WEB_PASSWORD=test -v /tmp/x/data:/data -v /tmp/x/config:/config emutracker-web`.
- CI lint: `actionlint .github/workflows/build.yml`.

## Conventions

- Text in the page and docs: plain, friendly English, British spelling ("colour", "licence").
- Nothing is loaded from other websites (no CDN fonts or scripts); the page has a strict
  Content-Security-Policy (`default-src 'self'`), so no inline scripts or `style=` attributes
  set by script, and no `on...=` handlers: put behaviour in `static/js/app.js`.
- Every state-changing request is a POST (or another non-GET) and passes the origin check; GETs
  change nothing.
- Colours only as CSS variables in `static/css/app.css` (light and dark); the accent is
  `#009AC7`.
- Save files with a temporary file swapped in (`write_safely` in `settings.py`), never a plain
  write: a crash mid-write must not leave a damaged file.
- Work that changes the collection runs inside `with T.COLLECTION_LOCK.hold(root):`, as in Emu
  Tracker.
- Source files carry `SPDX-License-Identifier: GPL-3.0-or-later`.

## Copied from Emu Tracker

Copied from Emu Tracker's desktop app (`src/emutracker/app/`) and adapted; keep them in step with
the originals (Emu Tracker's CLAUDE.md lists the same):

- `worker.py`: `Worker._job`, `Worker._remap`, `Worker._icon_urls` (and the icon rules).
- `ondisk.py`, `entry.py`.

(Arriving in build steps 2 and 3.)

## Working with the maintainer

- **Ask before committing or pushing.** Make the change, test it, report, then ask.
- Commit messages: a short summary line, a blank line, then bullet points of what changed and why.
- Commits must use the maintainer's GitHub noreply address (set for this repo:
  `git config user.name decimus476 && git config user.email "181378099+decimus476@users.noreply.github.com"`).
- Explain things plainly; the maintainer isn't a Python specialist. Test before reporting, say
  what was and wasn't tested, and give exact commands to run.
- Version numbers: patch = fixes; minor = features or settings-file changes; major = breaks existing
  setups.
