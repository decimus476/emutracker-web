# SPDX-License-Identifier: GPL-3.0-or-later
"""Problem banners on the dashboard (build step 7), most serious first:

  folder    the collection folder is missing, or can't be written to
  volume    in the container, nothing from the server is mounted at the collection folder:
            downloads would stay inside the container and be lost when it's updated
  busy      another copy of Emu Tracker (the desktop app, the command line) has the
            collection: downloads wait (jobs.py, "waiting") and start when it's free. Shown
            when a download here found it busy, or when /proc/locks shows another program
            holding the lock file (read only: taking the lock to test it could make that
            program's next step find it busy)
  limit     GitHub's hourly limit was reached in the last hour

Each has a key that changes when the problem does, so a banner you dismissed (the page
remembers it for the browser session) comes back when something new goes wrong.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from emutracker import tracker as T

from . import prefs

LIMIT_SHOWN_FOR = 3600          # a "rate limit reached" check result counts for this long
CONTAINER_MARKERS = ("/.dockerenv", "/run/.containerenv")


@dataclass
class Banner:
    kind: str                   # folder / volume / busy / limit
    tone: str                   # red / amber / blue
    title: str
    text: str
    action: str = ""            # a link's text and address, if there's something to do
    href: str = ""
    key: str = ""               # changes when the problem does (for dismissing)


def in_container() -> bool:
    return any(Path(p).exists() for p in CONTAINER_MARKERS)


def _rate_limited_at(store, now):
    """When a check last hit GitHub's hourly limit, within LIMIT_SHOWN_FOR, or None."""
    with store.lock:
        times = [v["fetched"] for v in store.data.values()
                 if T.RATE_LIMITED in (v.get("error") or "") and now - v["fetched"] < LIMIT_SHOWN_FOR]
    return max(times) if times else None


def held_elsewhere(root, proc_locks="/proc/locks") -> bool:
    """True if another program holds Emu Tracker's lock file in `root` (Linux; False when
    that can't be told, e.g. on some network shares)."""
    try:
        st = os.stat(Path(root) / T.LOCK_FILE)
        lines = Path(proc_locks).read_text(encoding="utf-8").splitlines()
    except OSError:
        return False                              # never locked here, or not Linux
    me = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
    for line in lines:      # "1: FLOCK  ADVISORY  WRITE 1234 08:02:5678 0 EOF" (" -> " = waiting)
        parts = line.split()
        if "->" in parts or len(parts) < 6:
            continue
        pid, where = parts[4], parts[5]
        if where == me and pid != str(os.getpid()):
            return True
    return False


def current(settings, downloads, store, now, container=None, mountinfo=None,
            proc_locks="/proc/locks") -> list:
    data = Path(settings.data_dir)
    out = []
    if not data.is_dir():
        out.append(Banner("folder", "red", "Collection folder not found",
                          f"Nothing is at {data}, so downloads can't start. Check the container's "
                          f"folder setting for {data}, or that the drive is connected.",
                          "Try again", "", key=f"folder:missing:{data}"))
    elif not os.access(data, os.W_OK | os.X_OK):
        out.append(Banner("folder", "red", "Can't save to the collection folder",
                          f"This container isn't allowed to write to {data}, so downloads can't "
                          f"start. Check the container's PUID / PGID settings and the folder's "
                          f"permissions.", "Try again", "", key=f"folder:readonly:{data}"))
    elif (in_container() if container is None else container) and \
            str(data) not in prefs.mount_points(mountinfo):
        out.append(Banner("volume", "amber", "The collection is inside the container",
                          f"No folder from the server is mounted at {data}, so downloads are kept "
                          f"inside the container and are lost when it's updated or recreated. Add a "
                          f"path for it in the container's settings.", key=f"volume:{data}"))

    if downloads.busy_since is not None or held_elsewhere(T.emulators_folder(data), proc_locks):
        out.append(Banner("busy", "amber", "Another copy of Emu Tracker is working on the collection",
                          "The desktop app or the command line is updating this collection. Downloads "
                          "here wait and start when it has finished.",
                          key=f"busy:{int(downloads.busy_since or 0)}"))

    limited = _rate_limited_at(store, now)
    if limited is not None:
        if T.GITHUB.get("token"):
            out.append(Banner("limit", "blue", "GitHub's hourly limit reached",
                              "Your token's 5,000 checks this hour are used up. Checks for GitHub "
                              "projects carry on when the hour is over.",
                              key=f"limit:{int(limited) // LIMIT_SHOWN_FOR}"))
        else:
            out.append(Banner("limit", "blue", "GitHub's hourly limit reached",
                              "Without a token GitHub allows 60 checks an hour. Checks for GitHub "
                              "projects carry on when the hour is over; a token raises the limit to "
                              "5,000.", "Add a token", "/settings#token",
                              key=f"limit:{int(limited) // LIMIT_SHOWN_FOR}"))
    return out
