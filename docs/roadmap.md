# Emu Tracker web roadmap

The plan agreed on 8 December 2026. Tick items off as they land, and keep this file up to date when
a decision changes. Every session working on emutracker-web should read it (CLAUDE.md links here).

## What it is

A web version of the Emu Tracker desktop app, for a Docker / Podman container on a home server or
NAS (Unraid first). It runs in the browser: no VNC, no remote desktop. It downloads the newest
releases of emulators, launchers and tools from their official release pages and archives old
versions, like the app. It collects the download files; it installs and updates nothing.

- **Its own project:** this repository, its own version numbers (from 0.1.0), issues and releases.
  Licence GPL-3.0-or-later, like Emu Tracker.
- **Built on Emu Tracker's image:** `FROM ghcr.io/decimus476/emutracker:<version>`, pinned. The
  backend (fetchers, `process`, `download_part`, checksums, unpacking, archiving, the emulator
  list) comes from that image and is used as it is. Dependabot opens a pull request when a new
  Emu Tracker image is released; CI tests it before it's merged.
- **Image:** `ghcr.io/decimus476/emutracker-web`, x86-64 and ARM64. The command line stays inside
  it (`docker exec ... python3 /app/emutracker.py ...`).
- **Copied, not shared:** a few parts of the desktop app (the download queue rules
  `Worker._job` / `_remap`, the helpers in `app/ondisk.py` and `app/entry.py`, the icon lookup
  `_icon_urls` and `_get`, the release-notes clean-up `notes_markdown`) were copied here and
  adapted, so the desktop app didn't have to change. Emu Tracker's CLAUDE.md lists them; when
  they change there, change them here.
- **Scope:** the same as Emu Tracker: an archival tool only. No BIOS, firmware, ROM handling or
  emulator setup.

## Who it's for

One owner on their home network. Several browser tabs at once are fine; there are no separate
accounts. Reaching it from outside the home is left to the owner's VPN or reverse proxy.

## Decisions

- **Server:** Python 3.12 (the image's), FastAPI + Uvicorn, Jinja2 templates.
- **Page:** plain HTML and CSS with **htmx** (bundled in `static/js`, pinned; no CDN, no build
  step, no Node). Live progress with Server-Sent Events. Nothing is loaded from other websites:
  fonts, logo and scripts are all served by the container, so it works without internet access
  in the browser and no third party sees it being used.
- **Fonts:** Russo One (copied from Emu Tracker, OFL) for the title and headings; the system's own
  font for everything else.
- **Port:** 8476 by default (`EMUTRACKER_WEB_PORT`). Plain HTTP inside the container; HTTPS
  through a reverse proxy (SWAG, Nginx Proxy Manager, Caddy) at its own address (a port or a
  subdomain). Running under a sub-path (`https://server/emutracker/`) is not supported for now;
  a base-path setting can be added if someone needs it.
- **Sign-in:** username and password from the container settings (`EMUTRACKER_WEB_USER`, default
  `admin`, and `EMUTRACKER_WEB_PASSWORD`). On by default: the container refuses to start without a
  password unless `EMUTRACKER_WEB_AUTH=off`. "Remember me" keeps you signed in for 30 days;
  sessions are kept on the server (so "Sign out on all devices" works). Cookies are HttpOnly,
  SameSite=Lax, and Secure when the page is reached over HTTPS.
- **Wrong passwords:** after 5 wrong tries from one address, that address waits 1 minute; if it
  keeps failing, 15 minutes. Each lock-out is written to the activity log. Behind a reverse proxy
  every visitor arrives from the proxy's address, so `EMUTRACKER_WEB_TRUSTED_PROXIES` names the
  proxy (an address or a range): only from there is the real visitor's address (X-Forwarded-For)
  believed, and each visitor is counted on their own. Without it, a guesser through the proxy
  would lock the owner out too.
- **Settings:** everything the web UI chooses is in its own file, `/config/web/webui.json`: what
  you follow, OSes, Linux formats, CPU types, old versions to keep, collection mode, per-entry
  channels, schedule, theme. Not `selection.json` (the command line's) or `gui.json`
  (the desktop app's). What you follow and each entry's channel are one setting:
  `"follow": {"emulator:dolphin": "both", "tool:retool": "stable", ...}` (stable / nightly /
  both). **Until it's saved** (the Follow page, step 4), the dashboard follows what's already in
  the collection, with the channels found there, so an existing collection shows up at once.
- **Release checks:** in the background, four at a time, for what you follow. A result older
  than 6 hours is checked again when it's shown; **Check now** checks everything at once, and
  **Retry** one entry. Results are kept in `/config/web/releases.json` (and whether a project is
  archived, asked weekly, in `projects.json`), icons in `/config/web/icons`. The page refreshes
  itself every few seconds while checks are running. The dashboard only reads the collection;
  the collection's `source_status.json` is written from step 3, with downloads.
- **Release notes** are the projects' own text, so they're shown as Markdown with every bit of
  HTML in them made harmless (`markdown-it-py`, its HTML switched off; links only http(s) and
  mailto, opening in a new tab; pictures shown as their text). Icons are only served when they
  are an ordinary picture (PNG, JPEG, GIF, WebP, ICO, BMP; never SVG).
- **Folders:** `/data` is the collection (`emulators/`, `launchers/`, `tools/`), `/config` holds
  settings, the GitHub token file and the cache. Files are written as `PUID` / `PGID`, like Emu
  Tracker's image.
- **Schedule:** built in (no cron). Daily at a set time in the container's `TZ`; a run does what
  Update all does. Trim after each run is off by default.
- **Works on its own, or with the desktop app:** the web UI doesn't rely on anything the desktop
  app saved; everything is set up in the browser, your own entries included. Both can be used,
  even on the same collection: they read and write the same files, and the collection lock is
  meant to stop them writing at the same time. But the lock hasn't been tested over a network
  share (SMB) yet (Emu Tracker's roadmap) and may not work there, so when both use the same
  storage location the docs recommend using one at a time. Inside the container the lock also
  keeps scheduled runs and the command line apart.
- **Tests:** standard `unittest` with FastAPI's test client, offline, a few seconds. Downloads are
  faked as in Emu Tracker's GUI tests.

## Design

Approved mock-ups (the maintainer's design canvas, private):
https://claude.ai/artifact/SavsccSPSkqQo97qbCYKoZ - Dashboard, Follow, Settings, Sign in, phone
Downloads.

- **Look:** Emu Tracker's Super Nintendo colours, with **#009AC7** as the accent (selected tab,
  headings in Settings, the tagline, "Signed in as", ticked boxes). Light and dark on every screen:
  a moon / sun button in the top bar, and Settings > Appearance: Light / Dark / Match my device.
- **Top bar:** the logo, **EMU TRACKER** (Russo One, italic) with SUPER EMULATOR DOWNLOAD SYSTEM
  under it, the tabs Emulators / Launchers / Tools / Follow / Settings, the theme button,
  "Signed in as ..." and Sign out.
- **Dashboard:**
  - A status strip: last run, next run, disk use, **Update all** (always asks first, listing what
    will update and the total size) and **Check now**.
  - Search and filters: All / Updates / Quiet or archived / Failed.
  - Tiles that fill the screen (at least 300 px each; three across at about 1360 px, more on wide
    screens; the page grows to 2000 px):
    - The icon (Emu Tracker's lookup; the letter tile when there's none), name, systems or
      description.
    - A channel badge under the name, always shown (STABLE / NIGHTLY / STABLE + NIGHTLY;
      PRE-RELEASE for launchers and tools). It links to the Follow page.
    - The status tag top right (Up to date / Downloading / Failed / QUIET), none when an update
      is waiting.
    - "On disk" and "Latest" versions.
    - A bottom row of three equal buttons: **Notes**, **Files**, then Update (yellow) /
      Pause / Retry, greyed out when up to date. Every tile in a row is the same height, and the
      versions line and the buttons always sit at the bottom of the tile, whatever the length of
      the name or description above them.
  - **Downloads / Activity log** in a column on the right that stays in view. On a phone it is
    its own screen, with a bottom tab bar.
  - **Notes** opens a window like the app's: name, version and release date, "Project:" with a
    link to the project page, the release notes (Stable / Nightly tabs when following both).
  - **Files** opens a window like Notes (changed from a side panel on 2026-12-08): where the files are in the collection (`emulators/PCSX2`), and
    each current and archived file with Download (to this computer). No network path or Copy
    path (decided 2026-12-08: the owner knows where the share is). On Unraid it also shows
    where that folder is on the server ("On the server: /mnt/user/..."), read from the
    container's mounts (`prefs.server_paths`): a path on the server itself, not a share's
    network address. **Delete** per file (red
    outline) and **Delete all files** (bottom left; Close on the right), both asking first
    (added 2026-12-09, with Emu Tracker 1.9.0's `T.delete_file` / `T.delete_all`): in a Normal
    collection deleted files stay deleted, and Download / Download all bring them back; in a
    data hoard Update all and the daily run download them again, so Delete all offers
    **Delete and stop following**. Not while that entry downloads. On phones each row wraps:
    the name, then the size and the buttons.
  - **Cancel** on a download asks first, with Keep downloading / Pause instead / Cancel download.
  - **Problem banners:** the collection folder is missing; the desktop app is working on the
    collection (the lock); GitHub's hourly limit (with a link to add a token).
  - **First start:** a welcome panel pointing to the Follow page.
- **Your own entries** (like the app's **+ Custom**): on the Follow page, **+ Add your own** on
  the Emulators / Launchers / Tools tabs opens a window: name, systems (emulators) or a one-line
  description (launchers, tools), then where its releases come from:
  - a project's **link**, recognised from what's pasted: **GitHub** (`owner/repo` or its link),
    **GitLab** (gitlab.com or a self-hosted GitLab), **Codeberg / Forgejo / Gitea** (any host),
    or **SourceForge** (a project page). The latest release's files are sorted by OS like the
    built-in entries; a link that isn't recognised is checked by asking the host what it runs.
  - or **direct download links** (each with its OS, or Auto-detect, plus an optional version
    label), for projects without a release page Emu Tracker can read.

  The window checks the source before saving it (the latest release and its files are shown), so
  a typo is caught at once. They're saved where
  the app and the command line keep them (`custom_emulators.json`... in the collection, through
  Emu Tracker's `add_custom_emulator` / `save_custom`), marked CUSTOM, and work like any other
  entry. **Remove** (Follow page, asks first) takes one off the list; its files stay on disk.
  No editing, as in the app: remove and add again. **Mock-up approved 2026-12-08** (the design
  canvas, "Follow: Add your own"): styled like the web page's own windows, not the desktop
  dialog, and **link first**: one field ("Paste a link to the project or to a download") and
  Check; then "Found it" with the latest release and its files sorted by system, or "That's a
  download" (its system, + Add another download link, an optional version), or a problem; only
  then Name (filled in), Systems / About and Follow it; Add works once the check has passed.
- **Follow page:** the projects table (follow tick, systems, status, channel per entry) for
  Emulators / Launchers / Tools, plus systems to download for, Linux formats, CPU types, the
  collection mode (normal / hoard lite / hoard) and old versions to keep. Channels are chosen only
  here.
- **Settings:** Schedule, Disk space (Trim now, asks first), GitHub token (write-only, never shown
  again), Folders (read-only), Appearance, Account (set in the container;
  Sign out on all devices), About (versions, licence).
- **Sign in:** logo, title, username, password, Remember me for 30 days.

## Later (not in 0.1.0)

Your own icons (upload), themes beyond light / dark, Verify, notifications
(Apprise / ntfy), a base-path setting, a network-aware lock if the SMB test needs one.
Sign-in through an identity provider (Authelia, Authentik...: trusting the user name their proxy passes on, or OpenID Connect); until then they can only stand in front as a second sign-in.
More than one user (asked for 2026-12-08): the container's user stays the owner; the owner adds
others in Settings > Account, kept in `/config/web/` with only a hash of each password (no change
to the container settings). To decide first: what other users may do (everything, or look and
download but not change Follow, Settings or the token); per-user lock-out and Change password.

## Work, in order

- [x] **0.1.0** - the first version, in steps on `main`, each tested and committed on its own.
  - [x] **1. Skeleton:** FastAPI app, sign-in (sessions, remember me, lock-out, origin check),
        top bar with light / dark, Dockerfile on `emutracker:1.7.1`, entrypoint (PUID / PGID,
        password required), CI (tests + image for x86-64 and ARM64; `:dev` from every push to
        main), Dependabot. Tried on Unraid from a custom template (2026-12-08): sign-in, lock-out,
        theme, remember me across a restart, files owned by PUID / PGID, no start without a
        password.
  - [x] **2. Dashboard (read-only):** the real list, release checks, status, versions on disk,
        icons, search and filters, Notes. Also Check now and Retry; Update all, Update /
        Download, Files and the Downloads column are there but greyed out until their steps.
  - [x] **3. Downloads:** the copied queue, live progress (SSE), pause / resume / cancel, Update
        all (asks first), Retry, the activity log. Download (nothing on disk yet) asks first
        too; download settings come from `webui.json` (defaults until step 6). Tried live with a
        real download (extract-xiso, Linux) on 2026-12-08.
  - [x] **4. Follow page** and `webui.json`: the projects table (follow tick, systems or
        description, status from what's already known, channel) on Emulators / Launchers /
        Tools tabs that keep unsaved ticks, systems, Linux formats, CPU types (all four of
        Emu Tracker's: x86-64, ARM64, x86 32-bit, ARM 32-bit), collection mode and old
        versions to keep. "Every build" now means the command line's rules
        (`T.choose_files`), so the formats and CPU types count. Defaults: everything ticked.
  - [x] **5. Your own entries:** the mock-up approved first, then Add (GitHub, GitLab,
        Codeberg / Forgejo / Gitea, SourceForge or direct links) and Remove. Needs an Emu Tracker
        release whose custom entries accept GitLab, Forgejo and SourceForge (its roadmap, 1.8.0);
        the Dockerfile moves to that version first. Built as approved: "+ Add your own" on the
        Follow page opens a window where a pasted link is checked in the background (the
        project and its latest files, or direct download links with a system each); a project
        already on the list is pointed out; Remove asks first and leaves the files. Entries
        added or removed by the desktop app or the command line show up on the next page load.
  - [x] **6. Settings** and the built-in schedule (trim, token, theme, account; the network
        path was dropped after it was built: the owner knows where the share is).
        As in the mock-up. The schedule is off until switched on (04:00 then); a run does what
        Update all does, at the set time in the container's `TZ` (UTC without it; `tzdata` is
        installed, so any zone works), once a day; a run missed by up to an hour (the server
        restarting) still starts, and switching it on after today's time waits for tomorrow.
        Trim now asks first, with what it would delete. The token goes in Emu Tracker's own
        token file (the command line uses it too), is checked with GitHub and never shown again;
        a token set in the container (`EMUTRACKER_GITHUB_TOKEN`) is only reported. The theme
        here is everyone's default; the top bar's button changes it for one browser.
  - [x] **7. The rest of the design:** Files panel, problem banners, first-start view, phone
        layout, a dark-mode pass over every screen. Built 2026-12-09, tried on the maintainer's
        Unraid server the same day:
        Files opens a window like Notes (only files it lists can be downloaded); banners for a
        missing or read-only collection folder, a collection that isn't a volume (in a
        container), another copy holding the collection lock (downloads now wait and retry
        every 30 s instead of failing) and GitHub's hourly limit, each hidden with × until it
        changes; the welcome panel's token tip; below 900 px a bottom bar (Library /
        Downloads / Follow / Settings), Downloads as a page of its own (`/downloads`) and an
        Emulators / Launchers / Tools switch; Sign out moves to Settings > Account on phones.
        Delete and Delete all files in the Files window (2026-12-09; the image moved to
        Emu Tracker 1.9.0 for them).
        - Follow page (agreed 2026-12-08, after trying step 4 on a phone): the systems column
          shows up to three systems then "+N more", which opens the full list in place
          (`<details>`, no script), on every screen size, as the mock-up's "Multi-system (25)"
          intended; launchers' and tools' descriptions cut to one line on phones. On phones each
          row becomes a compact card: tick + name + status, then the systems line, then the
          channel menu; the whole card toggles the tick; no sideways scrolling. Wide screens
          keep the table.
  - [x] **8. Release:** README (including the reverse-proxy setting, with an example for each
        common proxy), `compose.yaml`, Unraid template, the image made public on
        ghcr.io (Package settings > Change visibility), release 0.1.0.
        - [x] README (set-up for Unraid, Compose and `docker run`, the first time, reverse proxy
              with SWAG / Nginx Proxy Manager / Caddy / Traefik examples, banners),
              `docker/compose.yaml`, the Unraid template (2026-12-09; moved to
              `decimus476/unraid-templates` for Community Applications the same day).
        - [x] Try the Unraid template on the maintainer's server (2026-12-11: app is currently
              working as intended).
        - [x] Make the image public on ghcr.io; release 0.1.0 (2026-12-09).
- [x] **0.1.1** (2026-12-09): fixes from the code review (trim and downloads take turns, `*`
  refused as a trusted proxy, the online list daily, a new password ends sessions, the busy
  banner), on Emu Tracker 1.9.1.
- [x] **0.2.0** (2026-12-10): on Emu Tracker 1.10.0: **Arch packages** as a Linux format on the
  Follow page (saved choices of every format get it), and the 35 entries added to the list.
- [x] **0.3.0** (2026-12-10): on Emu Tracker 1.11.0 (`T.app_releases`): **New version** in the top bar when
  this web UI has a new release (checked at start-up and daily; a line in the Activity log), the
  **Release notes** page (what's new, how to update the container, your version's notes;
  Settings > About links it), `CHANGELOG.md` and GitHub releases with its notes from the tag build.
- [x] **0.4.0** (2026-12-22): on Emu Tracker 1.12.1 (its fixes and the 31 entries added to the list), and
  the web UI's own fixes from a code review: a failed check keeps the release found before it, Update
  all leaves out retired entries, the Downloads list says what happened to older versions, Trim now
  works while a download is paused.
