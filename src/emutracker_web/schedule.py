# SPDX-License-Identifier: GPL-3.0-or-later
"""The built-in schedule (build step 6): once a day at a set time, in the container's time zone
(TZ), a run does what Update all does - checks everything you follow, then downloads what's
new - and, if chosen, trims old versions afterwards. No cron: a thread looks every
TICK seconds whether a run is due. Also Trim now, from Settings.

The settings are webui.json's "schedule": {"on": bool, "time": "HH:MM", "trim": bool}.
What happened is kept in /config/web/schedule.json: when the schedule was last changed
("armed": a run is only due after that, so switching it on at 04:30 for 04:00 doesn't start
one at once), the last run and the last trim.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import threading
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from emutracker import tracker as T

from . import jobs, plans
from .settings import write_safely

log = logging.getLogger("emutracker_web")

TICK = 30                      # seconds between looks at the clock
CATCH_UP = 3600                # a run missed by up to this long (server restarting) still starts
TRIM_WAIT = 6 * 3600           # a scheduled trim waits this long at most for the run's downloads
DEFAULTS = {"on": False, "time": "04:00", "trim": False}
TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


def zone():
    """The container's time zone (TZ), or UTC. (zone, name to show, from TZ?)"""
    name = os.environ.get("TZ", "").strip().lstrip(":")
    if name:
        try:
            return ZoneInfo(name), name, True
        except (ZoneInfoNotFoundError, ValueError):
            log.warning("TZ=%s isn't a time zone this server knows: using UTC", name)
    return dt.timezone.utc, "UTC", False


def choices(data) -> dict:
    """webui.json's schedule, checked, over the defaults."""
    s = dict(DEFAULTS)
    saved = data.get("schedule") if isinstance(data, dict) else None
    if isinstance(saved, dict):
        if isinstance(saved.get("on"), bool):
            s["on"] = saved["on"]
        if isinstance(saved.get("time"), str) and TIME.fullmatch(saved["time"]):
            s["time"] = saved["time"]
        if isinstance(saved.get("trim"), bool):
            s["trim"] = saved["trim"]
    return s


class Schedule:
    def __init__(self, backend, checker, downloads, activity, clock=time.time):
        self.backend, self.checker, self.downloads, self.activity = backend, checker, downloads, activity
        self.clock = clock
        self.lock = threading.Lock()
        self.running = ""                        # "run" / "trim" while one is going on
        self.path = backend.settings.web_dir / "schedule.json"
        self.updates = None                      # updates.Updates: new versions of the web UI, daily

    # -- what happened --
    def state(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _note(self, **changes):
        with self.lock:
            data = self.state()
            data.update(changes)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_safely(self.path, json.dumps(data, indent=2) + "\n")

    def armed(self):
        """The schedule was changed (Settings saved with a different schedule)."""
        self._note(armed=self.clock())

    # -- when --
    def settings(self):
        return choices(self.backend.webui())

    def _moment(self, now, days=0):
        """Today's (or a later day's) set time, as a timestamp."""
        tz = zone()[0]
        hh, mm = map(int, self.settings()["time"].split(":"))
        day = dt.datetime.fromtimestamp(now, tz).date() + dt.timedelta(days=days)
        return dt.datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz).timestamp()

    def due(self, now=None) -> bool:
        now = self.clock() if now is None else now
        if not self.settings()["on"]:
            return False
        moment = self._moment(now)
        state = self.state()
        since = max(float(state.get("armed") or 0), float(state.get("last_run") or 0))
        return moment <= now < moment + CATCH_UP and moment > since

    def next_run(self, now=None):
        """When the next run starts (a timestamp), or None when the schedule is off."""
        now = self.clock() if now is None else now
        if not self.settings()["on"]:
            return None
        moment = self._moment(now)
        return moment if now < moment or self.due(now) else self._moment(now, 1)

    # -- the work --
    def start_loop(self):
        threading.Thread(target=self._loop, name="schedule", daemon=True).start()

    def _loop(self):
        while True:
            try:
                if self.due():
                    self.run_now()
            except Exception:                      # never stops the schedule
                log.exception("scheduled run")
            time.sleep(TICK)
            self.refresh_list()
            if self.updates:
                self.updates.check()               # once a day; never raises

    def refresh_list(self):
        """The online emulator list, once a day (T.check_online keeps the date, shared with
        the command line), schedule or not: a server that runs for weeks still gets new
        entries and fixed download pages."""
        try:
            T.check_online()
        except Exception as e:                     # never stops the schedule
            log.warning("Couldn't check the online emulator list: %s", e)

    def run_now(self, wait=False):
        """Start a run (in the background, unless wait). False if one is going on."""
        with self.lock:
            if self.running:
                return False
            self.running = "run"
        self._note(last_run=self.clock())
        worker = threading.Thread(target=self._run, name="scheduled-run", daemon=True)
        worker.start()
        if wait:
            worker.join()
        return True

    def _run(self):
        try:
            self.activity.add("Scheduled run: checking everything you follow")
            followed = self.backend.followed_entries()
            for entry, channels in followed:
                for nightly in channels:
                    self.checker.check_now(entry, nightly)
            settings = self.backend.download_settings()
            steps = plans.waiting(plans.update(self.backend, self.checker.store, settings,
                                               self.backend.followed_entries()))
            for s in steps:
                self.downloads.enqueue(s.entry, s.nightly, s.names, s.label)
            self.backend.on_disk(fresh=True)
            n = len({s.entry.id for s in steps})
            self.activity.add(f"Scheduled run: {n} entr{'y' if n == 1 else 'ies'} to update" if n else
                              "Scheduled run: everything is up to date")
            if self.settings()["trim"]:
                # the downloads archive old versions first (a paused one isn't waited for)
                if self.downloads.wait_idle(TRIM_WAIT):
                    self._trim("Scheduled run")
                else:
                    self.activity.add("Scheduled run: downloads are still going on, so old versions "
                                      "weren't trimmed today")
            self._note(last_result=f"{n} entr{'y' if n == 1 else 'ies'} updated" if n else "nothing new")
        finally:
            with self.lock:
                self.running = ""
            self.backend.measure()

    # -- trimming old versions --
    def trim_preview(self):
        """(versions, bytes) Trim now would delete, with the Follow page's "keep old versions"."""
        keep = self.backend.download_settings()["keep_old"]
        if not keep:
            return 0, 0
        return T.trim_archives(self.backend.root, keep, dry_run=True)

    def trim_now(self):
        """Trim in the background. False if a run or trim is going on."""
        with self.lock:
            if self.running:
                return False
            self.running = "trim"

        def work():
            try:
                self._trim("Trim now")
            finally:
                with self.lock:
                    self.running = ""
                self.backend.measure()
        threading.Thread(target=work, name="trim", daemon=True).start()
        return True

    def _trim(self, why):
        keep = self.backend.download_settings()["keep_old"]
        if not keep:
            self.activity.add(f"{why}: old versions are all kept (Follow page: keep old versions = 0)")
            return
        try:
            with self.downloads.hold("trim"), T.COLLECTION_LOCK.hold(self.backend.root):
                versions, freed = T.trim_archives(self.backend.root, keep)
        except jobs.Busy as e:
            self.activity.add(f"{why}: " + ("files are being downloaded" if e.why == "downloading" else
                                            "files are being deleted") + "; old versions weren't trimmed")
            return
        except T.FolderBusy:
            self.activity.add(f"{why}: another copy of Emu Tracker is working on the collection; "
                              f"old versions weren't trimmed")
            return
        except OSError as e:
            self.activity.add(f"{why}: trimming stopped: {e}")
            return
        self._note(last_trim=self.clock(), last_trim_text=(
            f"{versions} old version{'' if versions == 1 else 's'}, {plans.human(freed)} freed"
            if versions else "nothing to remove"))
        self.activity.add(f"{why}: removed {versions} old version{'' if versions == 1 else 's'} "
                          f"({plans.human(freed)}), keeping the newest {keep} of each" if versions else
                          f"{why}: no old versions beyond the newest {keep} of each")
