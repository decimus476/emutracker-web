# SPDX-License-Identifier: GPL-3.0-or-later
"""What each tile on the dashboard shows, worked out from the release checks and what's on
disk; the filters (All / Updates / Quiet or archived / Failed) and search; the status strip.

A tile's status, first match wins:
  checking   no result yet (the first check is running)
  failed     the last check failed (the error is shown on hover); Retry checks again
  retired / manual   the list says so (no longer available / a manual download)
  update     a newer release replaces files you have: no tag, a yellow Update button
  missing    nothing on disk yet: no tag, a Download button
  archived   the repository is archived (read-only for good)
  quiet      no release for over two years (QUIET 2Y+)
  ok         up to date
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from emutracker import tracker as T

from . import ondisk

FILTERS = {"all": "All", "updates": "Updates", "quiet": "Quiet / archived", "failed": "Failed"}
TAGS = {"checking": "Checking…", "failed": "Failed", "retired": "Retired", "manual": "Manual",
        "archived": "ARCHIVED", "ok": "Up to date"}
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


def channel_badge(entry, channels):
    label = entry.nightly_label.upper()
    if channels == [False, True]:
        return f"STABLE + {label}"
    return label if channels == [True] else "STABLE"


def short(text, n=24):
    return text if len(text) <= n else text[: n - 1] + "…"


def make_tile(backend, checker, icons, entry, channels) -> Tile:
    """The tile for one followed entry. Starts the checks and icon it still needs."""
    t = Tile(entry=entry, channels=channels, channel_badge=channel_badge(entry, channels),
             custom=bool(entry.cfg.get("custom")))
    root = backend.root
    have, outdated, latest, errors, dates, checking = set(), set(), [], [], [], False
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
        elif cached and cached["error"]:
            errors.append(cached["error"])
    t.have = ", ".join(sorted(have)) or "None"
    t.latest = " · ".join(latest) or ("…" if checking else "Unknown")
    t.latest_title = t.latest
    t.has_notes = bool(t.rels) or bool(T.release_page(entry.cfg))
    t.icon = icons.has(entry)

    archived = checker.project(entry.id).get("archived")
    age = T.days_since(max(dates)) if dates else None
    if checking and not t.rels and not errors:
        t.status = "checking"
    elif entry.cfg.get("retired"):
        t.status, t.tag_title = "retired", f"No longer available: {entry.cfg['retired']}"
    elif entry.cfg.get("manual"):
        t.status, t.tag_title = "manual", f"Manual download: {entry.cfg['manual']}"
    elif errors and not t.rels:
        t.status, t.tag_title = "failed", errors[0]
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

    # The third button. Downloads arrive in build step 3: until then only Retry works.
    if t.status == "failed":
        t.button, t.button_on = "Retry", not checker.busy(entry.id)
        t.button_title = "Check the latest release again"
    elif t.status == "update":
        t.button, t.button_title = "Update", "Newer: " + ", ".join(sorted(outdated))
    elif t.status == "missing":
        t.button, t.button_title = "Download", "Nothing downloaded yet"
    else:
        t.button, t.button_title = "Update", "Up to date"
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


def board(backend, checker, icons, kind, query="", filt="all") -> Board:
    pairs = backend.followed_entries(kind)
    tiles = [make_tile(backend, checker, icons, e, chans) for e, chans in pairs]
    counts = {"all": len(tiles), "updates": sum(t.update_waiting for t in tiles),
              "quiet": sum(t.quiet for t in tiles), "failed": sum(t.problem for t in tiles)}
    filt = filt if filt in FILTERS else "all"
    words = query.lower().split()
    shown = [t for t in tiles
             if (filt == "all" or (filt == "updates" and t.update_waiting)
                 or (filt == "quiet" and t.quiet) or (filt == "failed" and t.problem))
             and all(w in t.entry.search_text() for w in words)]
    busy = checker.any_busy() or icons.busy()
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
