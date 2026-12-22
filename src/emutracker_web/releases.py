# SPDX-License-Identifier: GPL-3.0-or-later
"""Release checks: the latest release of each followed entry and channel, checked in the
background and kept in /config/web/releases.json, so the page shows them at once after a
restart. Also whether a project's repository is archived (asked at most weekly,
projects.json).

Like the desktop app's ReleaseStore and Worker.fetch_now / check_project, except that a
check doesn't write the collection's source_status.json (the dashboard only reads the
collection; that comes with downloads).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

from emutracker import tracker as T

from .settings import write_safely

RECHECK_AFTER = 6 * 3600          # a result older than this is checked again when shown
RETRY_FAILED_AFTER = 10 * 60      # a check that failed (no network, GitHub's hourly limit)
PROJECT_RECHECK = 7 * 86400       # whether a repository is archived: asked weekly

log = logging.getLogger("emutracker_web")


class ReleaseStore:
    """{"<entry id>|stable" / "|nightly": {"rel": Release or None, "error": text, "fetched":
    time}}, in memory and in releases.json."""

    def __init__(self, path, clock=time.time):
        self.path, self.clock = path, clock
        self.lock = threading.Lock()
        self.data = {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        for k, v in (raw if isinstance(raw, dict) else {}).items():
            try:
                r = v.get("rel")
                rel = T.Release(r["version"], r["key"], [T.Asset(**a) for a in r["assets"]],
                                notes=r.get("notes", ""), date=r.get("date", ""),
                                url=r.get("url", ""), partial=bool(r.get("partial"))) if r else None
                self.data[k] = {"rel": rel, "error": str(v.get("error", "")),
                                "fetched": float(v.get("fetched", 0))}
            except (AttributeError, KeyError, TypeError, ValueError):
                continue

    @staticmethod
    def _k(eid, nightly):
        return f"{eid}|{'nightly' if nightly else 'stable'}"

    def get(self, eid, nightly):
        with self.lock:
            return self.data.get(self._k(eid, nightly))

    def put(self, eid, nightly, rel, error, keep_last=False):
        """Remember a check's result. keep_last: the check failed, so the release found before
        (if any) is still the latest known; it stays, with the error beside it."""
        with self.lock:
            if rel is None and keep_last:
                rel = (self.data.get(self._k(eid, nightly)) or {}).get("rel")
            self.data[self._k(eid, nightly)] = {"rel": rel, "error": error, "fetched": self.clock()}
            snapshot = json.dumps({k: {"rel": asdict(v["rel"]) if v["rel"] else None,
                                       "error": v["error"], "fetched": v["fetched"]}
                                   for k, v in self.data.items()})
            try:
                write_safely(self.path, snapshot)
            except OSError as e:
                log.warning("Couldn't save %s: %s", self.path, e)


class Checker:
    """Runs release checks in the background, four at a time; one check per entry and
    channel at once."""

    def __init__(self, store, projects_path, clock=time.time, workers=4, report=None):
        self.store, self.projects_path, self.clock = store, projects_path, clock
        self.report = report or (lambda text: None)      # e.g. the activity log
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix="check")
        self.lock = threading.Lock()
        self.running = set()              # (entry id, nightly) being checked or waiting
        self.futures = []
        try:
            self.projects = json.loads(projects_path.read_text(encoding="utf-8"))
            if not isinstance(self.projects, dict):
                self.projects = {}
        except (OSError, ValueError):
            self.projects = {}

    def busy(self, eid, nightly=None):
        with self.lock:
            return any(e == eid and (nightly is None or n == nightly) for e, n in self.running)

    def any_busy(self):
        with self.lock:
            return bool(self.running)

    def stale(self, eid, nightly):
        cached = self.store.get(eid, nightly)
        if cached is None:
            return True
        age = self.clock() - cached["fetched"]
        return age > (RETRY_FAILED_AFTER if self.failed(cached) else RECHECK_AFTER)

    @staticmethod
    def failed(cached):
        """A check that went wrong, whether or not an earlier one found a release (not a retired or manual-download entry, which have no
        release to find)."""
        err = cached["error"] if cached else ""
        return bool(err and not err.startswith(("No longer available", "Manual download")))

    def retry_failed(self, pairs):
        """Check again, now, every (entry, [nightly flags]) whose last check failed (e.g.
        after a GitHub token was saved)."""
        n = 0
        for entry, channels in pairs:
            for nightly in channels:
                if self.failed(self.store.get(entry.id, nightly)):
                    self.check(entry, nightly)
                    n += 1
        return n

    def check(self, entry, nightly):
        """Check an entry's channel in the background (unless it's being checked already)."""
        k = (entry.id, nightly)
        with self.lock:
            if k in self.running:
                return
            self.running.add(k)
            self.futures = [f for f in self.futures if not f.done()]
            self.futures.append(self.pool.submit(self._run, entry, nightly))

    def check_stale(self, pairs):
        """Check the (entry, [nightly flags]) whose last result is missing or old."""
        for entry, channels in pairs:
            for nightly in channels:
                if self.stale(entry.id, nightly):
                    self.check(entry, nightly)

    def wait(self, timeout=30):
        """Until every check started so far has finished (for the tests)."""
        with self.lock:
            futures = list(self.futures)
        for f in futures:
            f.result(timeout)

    def _run(self, entry, nightly):
        try:
            self.check_now(entry, nightly)
        except Exception:                 # never leave an entry "checking" for good
            log.exception("Checking %s failed", entry.name)
        finally:
            with self.lock:
                self.running.discard((entry.id, nightly))

    def check_now(self, entry, nightly):
        """Check one entry's latest release now (in this thread) and remember the result.
        Returns (release or None, error text)."""
        cfg = entry.cfg
        rel, err, failed = None, "", False
        if cfg.get("retired"):
            err = f"No longer available: {cfg['retired']}"
        elif cfg.get("manual"):
            err = f"Manual download: {cfg['manual']}"
        else:
            try:
                rel = T.fetch_release(cfg, nightly)
                if rel is None:
                    err = "No download links configured"
            except Exception as e:
                failed = True
                err = T.github_error(cfg.get("repo", ""), e) if cfg.get("source") == "github" else str(e)
                log.warning("%s: %s", entry.name, err)
                self.report(f"{entry.name}: couldn't check the latest release: {err}")
        self.store.put(entry.id, nightly, rel, err, keep_last=failed)
        if rel and not nightly:
            self.check_project(entry)
        return rel, err

    # -- archived projects --
    def project(self, eid):
        """What's known about a project's repository: {"archived": True / False / None} or {}."""
        with self.lock:
            return dict(self.projects.get(eid) or {})

    def check_project(self, entry):
        """Ask (at most weekly) whether the repository is archived. An error keeps what was
        known before."""
        if self.project(entry.id).get("checked", 0) > self.clock() - PROJECT_RECHECK:
            return
        try:
            archived = T.project_archived(entry.cfg)
        except Exception:
            return
        with self.lock:
            self.projects[entry.id] = {"archived": archived, "checked": self.clock()}
            snapshot = json.dumps(self.projects)
        try:
            write_safely(self.projects_path, snapshot)
        except OSError as e:
            log.warning("Couldn't save %s: %s", self.projects_path, e)
