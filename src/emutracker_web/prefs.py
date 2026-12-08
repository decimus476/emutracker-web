# SPDX-License-Identifier: GPL-3.0-or-later
"""The Settings page (build step 6): the schedule, the network path and the theme, saved
together in webui.json; the GitHub token (write-only, in Emu Tracker's own token file, shared
with the command line); disk space and Trim now; the account; about.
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
PATH_MAX = 300
TOKEN = re.compile(r"[A-Za-z0-9_]{20,255}")


@dataclass
class Prefs:
    """What the form shows and saves."""
    schedule: dict
    network_path: str
    theme: str
    errors: list = field(default_factory=list)


def theme_of(data) -> str:
    t = data.get("theme") if isinstance(data, dict) else None
    return t if t in THEMES else "auto"


def network_path_of(data) -> str:
    p = data.get("network_path") if isinstance(data, dict) else None
    return p.strip()[:PATH_MAX] if isinstance(p, str) else ""


def current(backend) -> Prefs:
    data = backend.webui()
    return Prefs(schedule.choices(data), network_path_of(data), theme_of(data))


def from_form(form) -> Prefs:
    errors = []
    when = (form.get("time") or "").strip()
    if not schedule.TIME.fullmatch(when):
        errors.append("The time of the daily run: hours and minutes, like 04:00.")
        when = schedule.DEFAULTS["time"]
    path = (form.get("network_path") or "").strip()
    if len(path) > PATH_MAX:
        errors.append(f"The network path is too long (at most {PATH_MAX} characters).")
        path = path[:PATH_MAX]
    if any(ord(c) < 32 for c in path):
        errors.append("The network path can't contain line breaks or tabs.")
        path = re.sub(r"[\x00-\x1f]", "", path)
    theme = form.get("theme") if form.get("theme") in THEMES else "auto"
    return Prefs({"on": form.get("schedule_on") == "on", "time": when,
                  "trim": form.get("schedule_trim") == "on"}, path, theme, errors)


def save(backend, prefs: Prefs):
    backend.save_webui(schedule=prefs.schedule, network_path=prefs.network_path, theme=prefs.theme)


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
def about(backend):
    cache = T.app_dirs()[1] / "definitions.json"
    try:
        listed = time.strftime("%Y-%m-%d", time.localtime(cache.stat().st_mtime))
    except OSError:
        listed = ""
    return {"web": __version__, "core": T.app_version(), "list_date": listed}

