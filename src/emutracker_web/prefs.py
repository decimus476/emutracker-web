# SPDX-License-Identifier: GPL-3.0-or-later
"""The Settings page (build step 6): the schedule and the theme, saved together in
webui.json; the GitHub token (write-only, in Emu Tracker's own token file, shared with the command line); disk space and Trim now; the account; about.
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, field

from emutracker import tracker as T

from . import __version__, schedule

THEMES = {"light": "Light", "dark": "Dark", "auto": "Match my device"}
TOKEN = re.compile(r"[A-Za-z0-9_]{20,255}")


@dataclass
class Prefs:
    """What the form shows and saves."""
    schedule: dict
    theme: str
    errors: list = field(default_factory=list)


def theme_of(data) -> str:
    t = data.get("theme") if isinstance(data, dict) else None
    return t if t in THEMES else "auto"


def current(backend) -> Prefs:
    data = backend.webui()
    return Prefs(schedule.choices(data), theme_of(data))


def from_form(form) -> Prefs:
    errors = []
    when = (form.get("time") or "").strip()
    if not schedule.TIME.fullmatch(when):
        errors.append("The time of the daily run: hours and minutes, like 04:00.")
        when = schedule.DEFAULTS["time"]
    theme = form.get("theme") if form.get("theme") in THEMES else "auto"
    return Prefs({"on": form.get("schedule_on") == "on", "time": when,
                  "trim": form.get("schedule_trim") == "on"}, theme, errors)


def save(backend, prefs: Prefs):
    backend.save_webui(schedule=prefs.schedule, theme=prefs.theme)


# -- the GitHub token --
class Token:
    """The token's state: where it comes from and what GitHub said about it (checked in the
    background after saving, and once after start-up when Settings is first shown)."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.lock = threading.Lock()
        self.result = None                 # (ok True / False / None, message, when)
        self.checking = False

    @staticmethod
    def from_env():
        return bool(os.environ.get(T.TOKEN_ENV, "").strip())

    @staticmethod
    def saved():
        return bool(T.GITHUB.get("token"))

    def save(self, text):
        """Save a pasted token (ValueError if it can't be one), then check it."""
        text = text.strip()
        if not TOKEN.fullmatch(text):
            raise ValueError("That doesn't look like a GitHub token: copy it again from GitHub "
                             "(letters, numbers and _, no spaces).")
        T.save_github_token(text)
        T.load_github_token()
        self.check()

    def remove(self):
        T.save_github_token("")
        T.load_github_token()
        with self.lock:
            self.result = None

    def check(self):
        with self.lock:
            if self.checking:
                return
            self.checking = True
            self.result = None
        threading.Thread(target=self._check, name="token-check", daemon=True).start()

    def _check(self):
        try:
            ok, message = T.check_github_token()
        except Exception as e:                       # never leaves it "checking"
            ok, message = None, f"couldn't check it with GitHub ({e})"
        with self.lock:
            self.result = (ok, message, self.clock())
            self.checking = False

    def wait(self, timeout=10):
        end = time.time() + timeout
        while self.checking and time.time() < end:
            time.sleep(0.02)


# -- disk space --
UNRAID_SHARES = "/mnt/user"         # where Unraid mounts its share file system (shfs)


def _unescape(text):
    """mountinfo writes spaces and the like as \\040 (octal)."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), text)


def _mounts(mountinfo=None):
    """[(root in its file system, mount point, file system type)] from /proc/self/mountinfo."""
    if mountinfo is None:
        try:
            with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as f:
                mountinfo = f.read()
        except OSError:
            return []
    out = []
    for line in mountinfo.splitlines():
        fields = line.split()
        if " - " not in line or len(fields) < 5:
            continue
        out.append((_unescape(fields[3]), _unescape(fields[4]), line.split(" - ", 1)[1].split()[0]))
    return out


def mount_points(mountinfo=None):
    """The folders something is mounted at (a volume, in a container)."""
    return {point for _, point, _ in _mounts(mountinfo)}


def server_paths(folders, mountinfo=None):
    """{folder: the same folder on the server} for the folders that are mounted from Unraid's
    shares: Docker doesn't tell a container the server's side of a volume, but Linux lists
    which folder of a file system is mounted where (/proc/self/mountinfo), and Unraid's
    shares are one file system ("shfs") at /mnt/user. Other setups: nothing (no guessing)."""
    wanted = {str(f).rstrip("/") or "/": str(f) for f in folders}
    found = {}
    for root, point, fstype in _mounts(mountinfo):
        if point in wanted and fstype == "fuse.shfs" and root.startswith("/"):
            found[wanted[point]] = UNRAID_SHARES + (root if root != "/" else "")
    return found


def about(backend):
    cache = T.app_dirs()[1] / "definitions.json"
    try:
        listed = time.strftime("%Y-%m-%d", time.localtime(cache.stat().st_mtime))
    except OSError:
        listed = ""
    return {"web": __version__, "core": T.app_version(), "list_date": listed}

