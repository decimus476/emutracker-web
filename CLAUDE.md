# CLAUDE.md: notes for working on emutracker-web

emutracker-web is the web version of the Emu Tracker desktop app, for a Docker / Podman container
on a home server or NAS. It downloads the newest releases of emulators, launchers and tools from
their official release pages and archives old versions, in the browser. It collects the download
files; it doesn't install or update the programs themselves.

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
| `src/emutracker_web/settings.py` | Settings from the environment (`EMUTRACKER_WEB_*`, folders). `EMUTRACKER_WEB_TRUSTED_PROXIES` takes addresses and ranges only: `*` is refused (anyone could pick their address and get past the lock-out). |
| `src/emutracker_web/auth.py` | Sign-in: password check, sessions (`/config/web/sessions.json`, with a slow salted hash of the user name and password they were made for: a new password or user name ends them all at the next start), the wrong-password lock-out. |
| `src/emutracker_web/app.py` | `create_app()`: the FastAPI app, middleware (sign-in, origin check, security headers), routes. |
| `src/emutracker_web/backend.py` | `Backend`: Emu Tracker's folders and lists for this process, the entries of each kind, what you follow (`webui.json`'s `"follow"`, else what's on disk), disk space. |
| `src/emutracker_web/releases.py` | `ReleaseStore` (`/config/web/releases.json`) and `Checker`: release checks in the background, archived projects (`projects.json`). |
| `src/emutracker_web/jobs.py` | `Downloads`: the download queue (two at a time), each `Job`'s progress, pause / resume / cancel; a job that finds the collection lock taken waits ("waiting", `busy_since`) and tries again every `BUSY_RETRY` seconds. The collection lock doesn't keep this server's own work apart, so `hold` (a trim: only when nothing is queued, downloading or waiting; jobs that start meanwhile wait, `WAITING_TRIM`) and `deleting` (deleting an entry's files by hand: not while it downloads or a trim runs) do; both raise `Busy`. `_job`, `_remap` and the progress class are copied (see below). |
| `src/emutracker_web/files.py` | The Files window: `listing` (where an entry's folder is, and Emu Tracker's own `T.stored_files`: its current files per channel from `manifest.json`, the `_archive` versions, newest first), `on_server` (on Unraid, where that folder is on the server, from `prefs.server_paths`: the container's mounts), `lookup` and `find`, which the routes use so that only listed files (no links leading out) can be downloaded or deleted. Deleting (`app.py`: `/ask/delete-file`, `/ask/delete-all`, then a POST to `/files/{kind}/{key}/delete` or `/delete-all`) goes through `T.delete_file` / `T.delete_all` (they take the collection lock: `FolderBusy` is shown in the window); not while that entry has a job (`Downloads.active_for`) or a trim runs. The answer is the Files window again, with `HX-Trigger: files-changed`, which redraws the board. |
| `src/emutracker_web/problems.py` | The dashboard's problem banners (`current`): the collection folder missing or read-only, not a volume in a container, another copy holding the lock (a job here found it busy, or `/proc/locks` shows another program holding it: read only, never taken to test), GitHub's hourly limit; each with a `key` that changes with the problem (× hides it until then, in app.js). |
| `src/emutracker_web/plans.py` | What Update, Download and Update all would fetch (the steps the questions list, with sizes); `wanted_names`: "every build" by the Follow page's choices (`T.choose_files`). |
| `src/emutracker_web/prefs.py` | The Settings page: reading and checking its form (`schedule`, `theme` in `webui.json`), the GitHub token (`Token`: saved in Emu Tracker's token file, checked in the background, never shown), About. |
| `src/emutracker_web/schedule.py` | `Schedule`: the daily run (Update all, then trim if chosen, through `Downloads.hold`) at the set time in the container's `TZ`, Trim now; what happened in `/config/web/schedule.json`. Its loop also fetches the online emulator list (`refresh_list`: `T.check_online`, once a day, schedule on or off). |
| `src/emutracker_web/follow.py` | The Follow page: its rows, reading and checking the submitted form, saving `webui.json` (`follow`, `oses`, `formats`, `cpu`, `collection`, `keep_old`). |
| `src/emutracker_web/own.py` | Your own entries: `Checks` (a pasted link checked in the background with Emu Tracker's `identify_link` / `source_problem` / `fetch_release`, kept an hour for Add), `entry_cfg` (the entry saved). `Backend.add_own` / `remove_own` save them where the desktop app and the command line keep them; `reload_custom` picks up their changes. |
| `src/emutracker_web/activity.py` | `ActivityLog` (the last 1,000 lines) and `Tee`, which copies the backend's printed output into it (not the web server's request lines). |
| `src/emutracker_web/dashboard.py` | What each tile shows (its status, versions, buttons), the filters and search, the status strip. |
| `src/emutracker_web/icons.py` | Icons fetched in the background, cached in `/config/web/icons`; only real pictures are served. |
| `src/emutracker_web/updates.py` | `Updates`: new versions of this web UI, from its GitHub releases (`T.app_releases`, one request at start-up and then daily from the schedule's loop; `EMUTRACKER_WEB_REPO` overrides the repository). `new_version` in every page (the top bar's **New version** link, purple like the desktop app's); `/release-notes` (`release_notes.html`): what's new since your version, how to update the container, your version's notes. |
| `src/emutracker_web/notes.py` | Release notes as safe HTML (`markdown-it-py`, no raw HTML, safe links only). |
| `src/emutracker_web/entry.py`, `ondisk.py` | Copied from Emu Tracker's desktop app (see below). |
| `src/emutracker_web/templates/` | Jinja2 pages: `base.html`, `_topbar.html`, `dashboard.html` (with `_board.html`, `_tile.html`: htmx swaps `#board` alone for searches, filters and the refresh while checking), `_jobs.html` and `_activity.html` (the side column, refreshed through `/events`), `_ask.html` (questions before Update all, Download, Cancel, Delete; `rows` for a short table, `no_url` for a Cancel that goes back to another window, buttons with `left` / `close: False`; `ask.html` without htmx), `follow.html` (one form holding all three tables; the tabs only show one), `settings.html` (the cards; the fields saved with Save join one form through `form="settings-form"`, as the token and the buttons have forms of their own), `_own.html` (the Add your own window, which replaces itself as the check goes on; `own.html` without htmx), `_notes.html` (the Notes window, or a page of its own without htmx), `_files.html` (the Files window; `files.html` without htmx), `_banners.html` (redrawn out of band with the board), `_side.html` (Downloads / Activity log: the dashboard's side column, and `downloads.html`, the phones' Downloads page). Below 900 px the top bar's tabs give way to `.bottombar` (in `_topbar.html`) and the dashboard's `.kind-switch`. |
| `src/emutracker_web/static/` | CSS (light and dark through CSS variables), `app.js`, bundled `htmx.min.js` (2.0.11), Russo One + OFL, the logo. |
| `docker/` | `Dockerfile` (`FROM ghcr.io/decimus476/emutracker:<version>`), `entrypoint.sh`, `compose.yaml`. The Unraid template lives in `decimus476/unraid-templates` (`templates/emutracker-web.xml`, with Community Applications' `ca_profile.xml`): it, `compose.yaml` and the README's set-up and reverse-proxy parts describe the same settings, so keep them in step with `settings.py`. |
| `requirements.txt`, `requirements-dev.txt` | Pinned packages for the image / for the tests. |
| `tests/` | `unittest` tests (`tests/_env.py` is imported first by every test module: throwaway folders and settings). |
| `CHANGELOG.md`, `scripts/changelog.py` | What's new in each version (new work under "Unreleased"). The release's GitHub text is its section (`scripts/changelog.py notes X.Y.Z`); the web UI shows it. |
| `.github/workflows/build.yml` | Tests, image build and smoke test on every push and pull request. **A push to `main` publishes the test image, `:dev`**; a `v*` tag publishes the release, `:X.Y.Z` and `:latest` (only if CHANGELOG.md has notes for it), then a GitHub release with those notes. |
| `.github/dependabot.yml` | Pull requests for updates: a new Emu Tracker image (weekly; its tests show whether the web UI still works on it), the Python packages and the workflow's actions (monthly). |

## Running and testing

- Tests: `python3 -m unittest discover -s tests` (needs `pip install -r requirements.txt -r
  requirements-dev.txt`, Python 3.11+). Offline, about half a minute, temporary folders. Run them before
  reporting a change, and add a test with a fix where one fits. Steps that use Emu Tracker's
  backend need its source: `EMUTRACKER_CORE_SRC=../emutracker/src` (CI checks out the version the
  Dockerfile pins). With `uv`, nothing needs installing first:
  `EMUTRACKER_CORE_SRC=../emutracker/src uv run -q --no-project --python 3.12 --with-requirements requirements.txt --with-requirements requirements-dev.txt python -m unittest discover -s tests`
- From source: `EMUTRACKER_WEB_PASSWORD=test EMUTRACKER_DATA=/tmp/x/data EMUTRACKER_CONFIG=/tmp/x/config
  PYTHONPATH=src:../emutracker/src python3 -m emutracker_web`, then open http://localhost:8476.
  Always use throwaway folders.
- Image: `podman build -f docker/Dockerfile -t emutracker-web .` then
  `podman run --rm -p 8476:8476 -e EMUTRACKER_WEB_PASSWORD=test -v /tmp/x/data:/data -v /tmp/x/config:/config emutracker-web`.
- CI lint: `actionlint .github/workflows/build.yml`.

## Conventions

- Text in the page and docs: plain, friendly English, British spelling ("colour", "licence"),
  except "License" in the README (as GitHub spells it). No em dashes, or spaced en dashes used the
  same way, in docs, page text or commit messages: use a colon, a comma, brackets or a new sentence.
- Nothing is loaded from other websites (no CDN fonts or scripts); the page has a strict
  Content-Security-Policy (`default-src 'self'`), so no inline scripts or `style=` attributes
  set by script, and no `on...=` handlers: put behaviour in `static/js/app.js`.
- Every state-changing request is a POST (or another non-GET) and passes the origin check; GETs
  change nothing (showing a page may start a release check that's due, nothing more).
- Nothing reaches the page unescaped: Jinja2 escapes everything; text from projects (release
  notes) only through `notes.render`; pictures from the internet only through `icons.py`.
- Anything that uses the network runs in the background (`Checker`, `Icons`); a page never
  waits for it. The tests replace `T.fetch_release`, `T.project_archived`, `T.download_part`,
  `T.identify_link` and `icons._get`.
- Live updates (the Downloads column, the activity log) come through Server-Sent Events
  (`/events`), which ends after `LIVE_SECONDS`; the browser reconnects by itself.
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

- `worker.py`: `Worker._job`, `Worker._remap` (in `jobs.py`), `Worker._icon_urls` and `_get`
  (in `icons.py`, with the icon rules).
- `bridge.py`: `make_progress_cls` (`Downloads.progress_class` in `jobs.py`: the methods
  `T.process` and `T.download_part` call, pause and cancel).
- `entry.py` (as it is, only the import of the backend changed).
- `ondisk.py` (the same, but without `wanted_names` and its `_CPU_LOCK`, left out on purpose: here
  "every build" is `plans.wanted_names`. Don't copy them back).
- `notes.py`: `_html_to_markdown`, `notes_markdown` (in `notes.py`).
- `packaging/changelog.py` (the repository's own, not the app's): `scripts/changelog.py`, with
  only the usage text changed.

## Working with the maintainer

- **Ask before committing or pushing.** Make the change, test it, report, then ask. (A push to
  `main` also updates the `:dev` image.)
- Commit messages: a short summary line, a blank line, then bullet points of what changed and why.
  Nothing after them: no `Co-Authored-By` or other AI attribution lines.
- Commits must use the maintainer's GitHub noreply address (set for this repo:
  `git config user.name decimus476 && git config user.email "181378099+decimus476@users.noreply.github.com"`).
- Explain things plainly; the maintainer isn't a Python specialist. Test before reporting, say
  what was and wasn't tested, and give exact commands to run.
- Version numbers: patch = fixes; minor = features or settings-file changes; major = breaks existing
  setups.
- Release notes: add a line under "## Unreleased" in `CHANGELOG.md` with each change users would
  notice. A release (by hand): `python3 scripts/changelog.py release X.Y.Z` (stops if
  Unreleased is empty), set `__version__` (and the Dockerfile's `FROM` if Emu Tracker moved),
  run the tests, commit "Version X.Y.Z", tag `vX.Y.Z`; the maintainer pushes. The workflow
  creates the GitHub release: don't make it by hand.
