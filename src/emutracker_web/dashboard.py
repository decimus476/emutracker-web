# SPDX-License-Identifier: GPL-3.0-or-later
"""What each tile on the dashboard shows, worked out from the release checks and what's on
disk; the filters (All / Updates / Quiet or archived / Failed) and search; the status strip.

A tile's status, first match wins:
  downloading / paused / waiting   a download job of the entry is queued, running, paused or
             waiting for the collection (another copy of Emu Tracker has it): Pause /
             Resume (the Downloads column has every job)
  checking   no result yet (the first check is running)
  failed     the last check failed, or the last download did (the error is shown on hover);
             Retry checks again / runs the download again. A failed check doesn't hide an
             update found before it
  retired / manual   the list says so (no longer available / a manual download)
  update     a newer release replaces files you have: no tag, a yellow Update button
  missing    nothing on disk yet: no tag, a Download button (asks first: every build)
  archived   the repository is archived (read-only for good)
  quiet      no release for over two years (QUIET 2Y+)
  ok         up to date
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field

from emutracker import tracker as T

from . import ondisk

FILTERS = {"all": "All", "updates": "Updates", "quiet": "Quiet / archived", "failed": "Failed"}
TAGS = {"checking": "Checking…", "failed": "Failed", "retired": "Retired", "manual": "Manual",
        "archived": "ARCHIVED", "ok": "Up to date", "downloading": "Downloading",
        "queued": "Queued", "paused": "Paused", "waiting": "Waiting"}
# the letter tile's colour, picked from the name as the desktop app does (theme.letter_icon)
TILE_COLOURS = 5


@dataclass
class Tile:
    entry: object
    channels: list
    status: str = "ok"
    tag: str = ""
    tag_title: str = ""
    channel_badge: str = "STABLE"
    have: str = ""
    latest: str = ""
    latest_title: str = ""
    button: str = "Update"
    button_on: bool = False
    button_title: str = ""
    button_url: str = ""          # POST here (or, with button_asks, GET the question first)
    button_asks: bool = False
    button_style: str = "off"     # off / update / dark
    has_notes: bool = False
    icon: bool = False
    custom: bool = False
    rels: dict = field(default_factory=dict)      # nightly -> Release

    @property
    def letter(self):
        return (self.entry.name[:1] or "?").upper()

    @property
    def colour(self):
        return sum(map(ord, self.entry.name)) % TILE_COLOURS + 1

    @property
    def update_waiting(self):
        return self.status == "update"

    @property
    def quiet(self):
        return self.status in ("quiet", "archived")

    @property
    def problem(self):
        return self.status == "failed"

    @property
    def busy(self):
        return self.status in ("downloading", "queued", "waiting")


def channel_badge(entry, channels):
    label = entry.nightly_label.upper()
    if channels == [False, True]:
        return f"STABLE + {label}"
    return label if channels == [True] else "STABLE"


def short(text, n=24):
    return text if len(text) <= n else text[: n - 1] + "…"


def make_tile(backend, checker, icons, downloads, entry, channels) -> Tile:
    """The tile for one followed entry. Starts the checks and icon it still needs."""
    t = Tile(entry=entry, channels=channels, channel_badge=channel_badge(entry, channels),
             custom=bool(entry.cfg.get("custom")))
    root = backend.root
    have, outdated, latest, errors, dates, checking = set(), set(), [], [], [], False
    checked = False                               # a channel whose last check found its release
    for nightly in channels:
        cached = checker.store.get(entry.id, nightly)
        if cached is None:
            checking = True
        if checker.stale(entry.id, nightly):
            checker.check(entry, nightly)
        rel = cached["rel"] if cached else None
        records = ondisk.channel_records(entry, root, nightly)
        have |= {r.get("version") or "?" for r in records.values()}
        if rel:
            t.rels[nightly] = rel
            if records:
                outdated |= ondisk.outdated_names(entry, rel, records, nightly)
            name = (entry.nightly_label.capitalize() + " " if nightly and len(channels) > 1 else "")
            latest.append(name + rel.version)
            if rel.date:
                dates.append(rel.date)
            checked = checked or not cached["error"]
        if cached and cached["error"]:            # (the release above is then an earlier check's)
            errors.append(cached["error"])
    t.have = ", ".join(sorted(have)) or "None"
    t.latest = " · ".join(latest) or ("…" if checking else "Unknown")
    t.latest_title = t.latest + (f" (the last check failed: {errors[0]})" if errors and t.rels else "")
    t.has_notes = bool(t.rels) or bool(T.release_page(entry.cfg))
    t.icon = icons.has(entry)

    archived = checker.project(entry.id).get("archived")
    age = T.days_since(max(dates)) if dates else None
    job = downloads.latest_for(entry.id)
    job_failed = job is not None and job.state in ("failed", "no disk space")
    if job is not None and job.active:
        t.status = "downloading" if job.state == "running" else job.state
        t.tag_title = job.state_label + ": " + job.title
    elif checking and not t.rels and not errors:
        t.status = "checking"
    elif entry.cfg.get("retired"):
        t.status, t.tag_title = "retired", f"No longer available: {entry.cfg['retired']}"
    elif entry.cfg.get("manual"):
        t.status, t.tag_title = "manual", f"Manual download: {entry.cfg['manual']}"
    elif errors and not checked and not outdated:
        t.status, t.tag_title = "failed", errors[0]
    elif job_failed:
        t.status, t.tag_title = "failed", f"The download failed: {job.detail}"
    elif outdated:
        t.status = "update"
    elif not have:
        t.status = "missing"
    elif archived:
        t.status = "archived"
        t.tag_title = ("The project's repository is archived (read-only): it won't get new releases. "
                       "The files you have still work.")
    elif age is not None and age > T.INACTIVE_DAYS:
        t.status = "quiet"
        t.tag = f"QUIET {age // 365}Y+"
        t.tag_title = (f"No new release since {max(dates)} (over {age // 365} years). It may be "
                       f"finished, paused or abandoned.")
    else:
        t.status = "ok"
    if not t.tag:
        t.tag = TAGS.get(t.status, "")

    # The third button
    kind, key = entry.kind, entry.key
    if t.status in ("downloading", "queued", "waiting"):
        t.button, t.button_url, t.button_style = "Pause", f"/jobs/{job.id}/pause", "dark"
        t.button_title = "Pause: the partial download is kept, and Resume carries on"
    elif t.status == "paused":
        t.button, t.button_url, t.button_style = "Resume", f"/jobs/{job.id}/resume", "update"
        t.button_title = "Carry on from where it stopped"
    elif t.status == "failed" and job_failed and t.rels:
        t.button, t.button_url, t.button_style = "Retry", f"/jobs/{job.id}/resume", "update"
        t.button_title = "Try the download again (a partial download carries on)"
    elif t.status == "failed":
        t.button, t.button_url, t.button_style = "Retry", f"/check/{kind}/{key}", "update"
        t.button_title = "Check the latest release again"
        if checker.busy(entry.id):
            t.button_url = ""
    elif t.status == "update":
        t.button, t.button_url, t.button_style = "Update", f"/download/{kind}/{key}", "update"
        t.button_title = "Download the newer versions of your files: " + ", ".join(sorted(outdated))
    elif t.status == "missing" and t.rels:
        t.button, t.button_url, t.button_style = "Download", f"/ask/download/{kind}/{key}", "primary"
        t.button_asks, t.button_title = True, "Download every build of the latest release (asks first)"
    else:
        t.button, t.button_title = ("Download", "Nothing to download yet") if t.status == "missing" \
            else ("Update", "Up to date" if t.status == "ok" else "Nothing to update")
    t.button_on = bool(t.button_url)
    return t


@dataclass
class Board:
    kind: str
    tiles: list
    shown: list
    counts: dict
    query: str
    filter: str
    busy: bool


def _words(text):
    return re.findall(r"[a-z0-9]+", text.lower())


# Nicknames people search with that aren't the list's own codes (system code -> more words)
NICKNAMES = {"ps1": ["psx"], "gcn": ["gc"], "pce": ["tg16"], "snes": ["sfc"], "nes": ["fc"],
             "md": ["gen"], "vita": ["psv", "psvita"]}
_codes = {"seen": None, "by_name": {}}


def system_codes():
    """{system name: [its short code and nicknames]}, from the emulator list's "systems" table
    (the online copy when there is one, else the list Emu Tracker came with)."""
    files = [T.app_dirs()[1] / "definitions.json", T.builtin_definitions_path()]
    seen = []
    for f in files:
        try:
            seen.append((str(f), f.stat().st_mtime))
        except OSError:
            pass
    if seen != _codes["seen"]:
        by_name = {}
        for f in reversed(files):                # the online copy last: its codes win
            try:
                table = json.loads(f.read_text(encoding="utf-8")).get("systems") or {}
            except (OSError, ValueError, AttributeError):
                continue
            for code, name in table.items() if isinstance(table, dict) else ():
                if isinstance(code, str) and isinstance(name, str):
                    by_name[name] = [code] + NICKNAMES.get(code, [])
        _codes.update(seen=seen, by_name=by_name)
    return _codes["by_name"]


def matches(entry, query) -> bool:
    """Search: every word typed starts a word of the entry's name, systems or description, or
    is one of its systems' short codes in full (ps2, n64, gba... and a few nicknames: psx,
    gc...), and a number is a whole number there - so "playstation 2" finds PlayStation 2 emulators, not every one
    with PlayStation and an Atari 2600 or a CPS-2."""
    have = _words(entry.search_text())
    codes = system_codes()
    whole = set(have)                    # words that must be typed in full: numbers and codes
    for name in entry.cfg.get("systems") or []:
        for code in codes.get(name, ()):
            whole.update(_words(code))
    for w in _words(query):
        if w in whole:
            continue
        if w.isdigit() or not any(h.startswith(w) for h in have):
            return False
    return True


def board(backend, checker, icons, downloads, kind, query="", filt="all") -> Board:
    pairs = backend.followed_entries(kind)
    tiles = [make_tile(backend, checker, icons, downloads, e, chans) for e, chans in pairs]
    counts = {"all": len(tiles), "updates": sum(t.update_waiting for t in tiles),
              "quiet": sum(t.quiet for t in tiles), "failed": sum(t.problem for t in tiles)}
    filt = filt if filt in FILTERS else "all"
    shown = [t for t in tiles
             if (filt == "all" or (filt == "updates" and t.update_waiting)
                 or (filt == "quiet" and t.quiet) or (filt == "failed" and t.problem))
             and matches(t.entry, query)]
    busy = (checker.any_busy() or icons.busy() or downloads.any_active()
            or any(t.status == "checking" for t in tiles))      # a tile waiting for its result
    return Board(kind, tiles, shown, counts, query, filt, busy)


def when(ts, clock=time.time):
    """A time for people: "today 14:02", "yesterday 09:10" or "3 Dec 14:02"."""
    t, now = time.localtime(ts), time.localtime(clock())
    hm = time.strftime("%H:%M", t)
    if t.tm_year == now.tm_year and t.tm_yday == now.tm_yday:
        return f"today {hm}"
    if time.strftime("%Y-%m-%d", time.localtime(clock() - 86400)) == time.strftime("%Y-%m-%d", t):
        return f"yesterday {hm}"
    return f"{t.tm_mday} {time.strftime('%b', t)} {hm}"


def status_strip(backend, checker, clock=time.time):
    """(title, details) for the strip at the top of the dashboard."""
    pairs = backend.followed_entries()
    times = [c["fetched"] for e, chans in pairs for n in chans
             if (c := checker.store.get(e.id, n))]
    n = len(pairs)
    parts = [f"{n} followed"]
    if checker.any_busy():
        parts.insert(0, "Checking for new releases…")
    elif times:
        parts.insert(0, f"Last checked {when(min(times), clock)}")
    title = " · ".join(parts)
    if backend.usage:
        current, archived, _ = backend.usage
        details = f"{T.human(current + archived)} in the collection ({T.human(archived)} older versions)"
    elif backend.measuring:
        details = "Measuring the space the collection uses…"
    else:
        details = "Nothing downloaded yet" if not n else ""
    return title, details
