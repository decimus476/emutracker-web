# SPDX-License-Identifier: GPL-3.0-or-later
"""New versions of the web UI: its releases on GitHub, fetched at start-up and once a day (one
request), for the top bar's "New version" link and the Release notes page. The notes are each
release's text, which the release workflow takes from CHANGELOG.md."""

import logging
import os
import threading
import time

from emutracker import tracker as T

from . import __version__

log = logging.getLogger(__name__)

WEB_REPO = "decimus476/emutracker-web"      # EMUTRACKER_WEB_REPO overrides it (a fork)
CHECK_EVERY = 24 * 3600


def web_repo() -> str:
    return (os.environ.get("EMUTRACKER_WEB_REPO") or WEB_REPO).strip()


def releases_page(version: str = "") -> str:
    base = f"https://github.com/{web_repo()}/releases"
    return f"{base}/tag/v{version}" if version else base


class Updates:
    def __init__(self, clock=time.time, report=None):
        self.clock, self.report = clock, report
        self.releases = None              # every published release, newest first; None = not fetched
        self.error = ""                   # why the last check failed
        self.checked = 0.0
        self.lock = threading.Lock()
        self.checking = False             # a check started by check_soon is going on
        self._told = ""                   # the newest version the activity log was told about

    def check(self, force=False):
        """Fetch the releases, at most once a day unless forced. Never raises."""
        with self.lock:
            if not force and self.clock() - self.checked < CHECK_EVERY:
                return
            self.checked = self.clock()
        try:
            data = T.get_json(f"https://api.github.com/repos/{web_repo()}/releases?per_page=30")
            releases, error = T.app_releases(data), ""
        except Exception as e:                       # offline, GitHub's hourly limit...
            log.warning("Couldn't check for a new version: %s", e)
            releases, error = None, str(e)
        with self.lock:
            if releases is not None:
                self.releases = releases
            self.error = error
        newer = self.newer()
        if newer and newer[0]["version"] != self._told and self.report:
            self._told = newer[0]["version"]
            self.report(f"Emu Tracker web {newer[0]['version']} is available (you have {__version__}): "
                        "see Release notes")

    def check_soon(self):
        """Check now, in the background (once at a time)."""
        with self.lock:
            if self.checking:
                return
            self.checking = True

        def work():
            try:
                self.check(force=True)
            finally:
                self.checking = False
        threading.Thread(target=work, name="release-notes", daemon=True).start()

    def newer(self) -> list:
        """The releases newer than this version, newest first."""
        mine = T.version_tuple(__version__)
        return [r for r in self.releases or [] if T.version_tuple(r["version"]) > mine]

    def mine(self):
        """This version's release, if GitHub has it (not for a development build)."""
        mine = T.version_tuple(__version__)
        return next((r for r in self.releases or [] if T.version_tuple(r["version"]) == mine), None)

    def latest(self) -> str:
        """The newest version, if newer than this one, else ""."""
        newer = self.newer()
        return newer[0]["version"] if newer else ""
