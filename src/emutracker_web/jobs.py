# SPDX-License-Identifier: GPL-3.0-or-later
"""Downloads: the queue of download jobs, their live progress, pause / resume / cancel.

A job is one entry and channel, and which of its files: a set of file names, None = "update
what I have" (the files that replace older ones on disk), ondisk.ALL_FILES = every build of
the latest release for the operating systems chosen, or ALL_WITH_EXTRAS (data hoard).
Two jobs run at once; one job per entry at a time. Each runs Emu Tracker's `process()` inside
the collection lock, so the command line (or the desktop app) never works on it at the same
time. A job that finds the lock taken waits ("waiting") and tries again every BUSY_RETRY
seconds; the dashboard shows a banner meanwhile (`busy_since`).

That lock only keeps other programs out: inside this server, `hold` keeps trimming apart
from downloads (a trim starts only when no download is queued, running or waiting, and a
job that starts during a trim waits for it), and `deleting` keeps deleting an entry's files
by hand apart from its downloads and from a trim.

`Downloads._job`, `_remap` and `progress_class` are copied from Emu Tracker's desktop app
(src/emutracker/app/worker.py, Worker._job / _remap, and app/bridge.py, make_progress_cls):
keep them in step with the originals. Instead of Qt signals they update the job's record,
which the page reads (`version` goes up with every change, for the live updates).
"""

from __future__ import annotations

import contextlib
import itertools
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from emutracker import tracker as T

from . import ondisk, plans

FRESH_FOR_DOWNLOAD = 3600        # a cached release older than this is checked again first
KEEP_FINISHED = 50               # finished jobs listed (the oldest go first)
BUSY_RETRY = 30                  # seconds between tries while another copy has the collection
ACTIVE = ("queued", "running", "paused", "waiting")
DONE_OK = ("updated", "up to date", "unpacked", "skipped")
# state -> (label, colour class) for the page
STATES = {"queued": "Queued", "running": "Downloading", "updated": "Done", "up to date": "Up to date",
          "unpacked": "Unpacked", "skipped": "Nothing to do", "failed": "Failed",
          "no disk space": "No disk space", "paused": "Paused", "cancelled": "Cancelled",
          "waiting": "Waiting"}
WAITING = ("Waiting: another copy of Emu Tracker (the desktop app or the command line) is "
           "working on the collection. It starts when that has finished.")
WAITING_TRIM = "Waiting: old versions are being trimmed. It starts when that has finished."
DOWNLOADING = ("queued", "running", "waiting")   # what a trim waits for (paused jobs don't run)


class Busy(Exception):
    """A trim or a delete can't start now: why = "downloading" (a download of that entry, or
    for a trim any download) or "tidying" (a trim or a delete by hand is going on)."""

    def __init__(self, why):
        super().__init__(why)
        self.why = why


class JobCancelled(Exception):
    """Raised inside a download when you press Cancel (the partial file is deleted)."""


@dataclass
class Job:
    id: int
    entry: object
    nightly: bool
    names: object
    label: str
    exact: bool = False
    state: str = "queued"
    detail: str = ""
    files: dict = field(default_factory=dict)    # file key -> {"name", "total", "done", "ok"}
    stopping: str = ""                           # "pause" / "cancel" asked, not done yet
    replaced: str = ""                           # what happened to the versions it replaced

    @property
    def title(self):
        return self.entry.name + (f" ({self.entry.nightly_label})" if self.nightly else "")

    @property
    def active(self):
        return self.state in ACTIVE

    @property
    def state_label(self):
        if self.stopping:
            return "Pausing…" if self.stopping == "pause" else "Cancelling…"
        return STATES.get(self.state, self.state.capitalize())

    @property
    def current(self):
        """The file being downloaded now (or the last one), for the row."""
        files = list(self.files.values())
        running = [f for f in files if f["ok"] is None]
        return (running or files or [None])[-1]


def _replaced(before, after):
    """Whether a download retired files: {path: record} on disk before and after it."""
    return any(p not in after or (after[p].get("version") != r.get("version")
                                  and after[p].get("sig") != r.get("sig")) for p, r in before.items())


class Downloads:
    def __init__(self, backend, checker, activity, workers=2):
        self.backend, self.checker, self.activity = backend, checker, activity
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix="job")
        self.lock = threading.RLock()
        self.status_lock = threading.Lock()
        self.entry_locks = {}
        self.ids = itertools.count(1)
        self.jobs = {}                   # job id -> Job, oldest first
        self.flags = {}                  # job id -> "pause" / "cancel"
        self.part_keys = {}              # job id -> partial-download paths it started
        self.futures = []
        self.version = 0
        self.log_ready = False
        self.busy_since = None           # when a job last found the collection busy (None: not now)
        self.retry_after = BUSY_RETRY
        self.held = ""                   # "trim" while old versions are trimmed: jobs wait
        self.parked = []                 # ids of the jobs waiting for that
        self.tidying = threading.Lock()  # a trim or a delete by hand: one at a time

    # -- reading --
    def changed(self):
        with self.lock:
            self.version += 1

    def listing(self):
        """The jobs, newest first."""
        with self.lock:
            return list(reversed(self.jobs.values()))

    def get(self, job_id):
        with self.lock:
            return self.jobs.get(job_id)

    def any_active(self):
        with self.lock:
            return any(j.active for j in self.jobs.values())

    def downloading(self):
        """True while a job is queued, downloading or waiting to start (paused ones don't count)."""
        with self.lock:
            return any(j.state in DOWNLOADING for j in self.jobs.values())

    def wait_idle(self, timeout, step=1.0):
        """Until no job is queued, downloading or waiting; False if that took over `timeout`."""
        end = time.monotonic() + timeout
        while self.downloading():
            if time.monotonic() > end:
                return False
            time.sleep(step)
        return True

    @contextlib.contextmanager
    def hold(self, why="trim"):
        """Trimming: only when nothing downloads (else Busy), and jobs that start meanwhile
        wait until it has finished."""
        if not self.tidying.acquire(blocking=False):
            raise Busy("tidying")
        try:
            with self.lock:
                if self.downloading():
                    raise Busy("downloading")
                self.held = why
                self.version += 1
            try:
                yield
            finally:
                with self.lock:
                    self.held, parked, self.parked = "", self.parked, []
                    self.version += 1
                for job_id in parked:
                    self._try_again(job_id)
        finally:
            self.tidying.release()

    @contextlib.contextmanager
    def deleting(self, eid):
        """Deleting an entry's files by hand: not while it downloads (Busy("downloading")) or a
        trim runs (Busy("tidying")). A download of it queued meanwhile starts afterwards."""
        if not self.tidying.acquire(blocking=False):
            raise Busy("tidying")
        try:
            with self.lock:
                entry_lock = self.entry_locks.setdefault(eid, threading.Lock())
            if not entry_lock.acquire(blocking=False):
                raise Busy("downloading")
            try:
                if self.active_for(eid):
                    raise Busy("downloading")
                yield
            finally:
                entry_lock.release()
        finally:
            self.tidying.release()

    def active_for(self, eid):
        """True while a job of this entry (any channel) is queued, downloading or paused."""
        with self.lock:
            return any(j.active for j in self.jobs.values() if j.entry.id == eid)

    def latest_for(self, eid):
        """The newest job of an entry (any channel), or None."""
        with self.lock:
            for j in reversed(self.jobs.values()):
                if j.entry.id == eid:
                    return j
        return None

    def wait(self, timeout=30):
        """Until every job queued so far has finished (for the tests)."""
        with self.lock:
            futures = list(self.futures)
        for f in futures:
            f.result(timeout)

    # -- the queue --
    def enqueue(self, entry, nightly, names, label, exact=False):
        """Queue a download (see the module's docstring for `names`). Returns the Job."""
        job = Job(next(self.ids), entry, nightly, names, label, exact)
        with self.lock:
            self.jobs[job.id] = job
            self._forget_old()
            self.futures = [f for f in self.futures if not f.done()]
            self.futures.append(self.pool.submit(self._job, job.id, entry, nightly, names, exact))
            self.version += 1
        self.activity.add(f"{job.title}: queued ({label})")
        return job

    def _forget_old(self):
        done = [j.id for j in self.jobs.values() if not j.active]
        for job_id in done[:max(0, len(done) - KEEP_FINISHED)]:
            self.jobs.pop(job_id, None)

    def stop(self, job_id, how):
        """Pause or cancel a queued / running job (a running download stops at its next
        block of data); cancel of a paused job deletes what it had downloaded."""
        job = self.get(job_id)
        if job is None or not job.active:
            return False
        if job.state == "paused":
            if how == "cancel":
                self.discard_partial(job_id)
                self._set(job, "cancelled", "")
            return True
        if job.state == "waiting":               # between tries: nothing is running to stop
            self._set(job, "paused" if how == "pause" else "cancelled", "")
            self._settle_busy()
            return True
        self.flags[job_id] = how
        job.stopping = how
        self.changed()
        return True

    def resume(self, job_id):
        """Carry on with a paused job, or try a failed one again: a new job with the same
        files (the old row goes)."""
        job = self.get(job_id)
        if job is None or job.state not in ("paused", "failed", "no disk space", "cancelled"):
            return None
        with self.lock:
            self.jobs.pop(job_id, None)
        return self.enqueue(job.entry, job.nightly, job.names, job.label, job.exact)

    def _try_again(self, job_id):
        """A waiting job's next try (from a timer)."""
        job = self.get(job_id)
        if job is None or job.state != "waiting":
            return                               # paused, cancelled or cleared meanwhile
        with self.lock:
            self.futures = [f for f in self.futures if not f.done()]
            self.futures.append(self.pool.submit(self._job, job_id, job.entry, job.nightly,
                                                 job.names, job.exact))

    def _settle_busy(self):
        """No job waits for the collection any more: the banner goes."""
        with self.lock:
            if not any(j.state == "waiting" for j in self.jobs.values()):
                self.busy_since = None
                self.version += 1

    def clear_finished(self):
        with self.lock:
            for job_id in [j.id for j in self.jobs.values() if not j.active]:
                self.jobs.pop(job_id, None)
            self.version += 1

    def discard_partial(self, job_id):
        """Cancel of a paused job: delete the partial downloads it left behind."""
        for key in self.part_keys.pop(job_id, ()):
            for path in (Path(key), Path(key + ".json")):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _set(self, job, state, detail):
        with self.lock:
            job.state, job.detail = state, detail
            if state not in ("queued", "running"):
                job.stopping = ""
            self.version += 1
        if state not in ("queued", "running"):
            self.activity.add(f"{job.title}: {STATES.get(state, state).lower()}"
                              + (f", {detail}" if detail else ""))

    def _prepare(self, root):
        """Before the first download: Emu Tracker's settings for this run, its log in the
        collection (emutracker.log, like the desktop app) and older folder layouts tidied."""
        s = self.backend.download_settings()
        plans.apply_choices(s)
        T.SETTINGS.update(unpack=s["unpack"], layout="by_os", hoard=s["collection"] != "normal",
                          keep_archived=s["keep_old"], jobs=3)
        T.POLICY["mode"] = "delete" if s["old_versions"] == "delete" else "archive"
        if not self.log_ready:
            T.setup_log(root)
            T.upgrade_layout(root)
            self.log_ready = True
        return s

    # -- copied from Emu Tracker's desktop app (Worker._job), adapted --
    def _job(self, job_id, entry, nightly, names, exact=False):
        """Run one download job: the chosen files of one entry and channel, through tracker's
        process(). One job per emulator at a time (a lock each); reports its state to the
        Downloads list, and handles pause / cancel."""
        job = self.jobs.get(job_id)
        with self.lock:
            lock = self.entry_locks.setdefault(entry.id, threading.Lock())
        with lock:
            if job is None or job.state in ("paused", "cancelled"):   # stopped while waiting
                return
            if self.flags.get(job_id):               # paused / cancelled while queued
                self._set(job, "paused" if self.flags.pop(job_id) == "pause" else "cancelled", "")
                self._settle_busy()
                return
            was_waiting = job.state == "waiting" and job.detail == WAITING     # for the collection
            with self.lock:
                if self.held:                    # old versions are being trimmed: start afterwards
                    job.state, job.detail = "waiting", WAITING_TRIM
                    self.parked.append(job_id)
                    self.version += 1
                    return
                job.state, job.detail = "running", ""
                self.version += 1
            root, status, err = self.backend.root, "failed", ""
            busy = False                         # another copy has the collection: not the source's fault
            try:
                if root is None:
                    raise RuntimeError("no download location set")
                cached = self.checker.store.get(entry.id, nightly)
                rel = cached and cached["rel"]
                stale = not rel or cached["error"] or self.checker.clock() - cached["fetched"] > FRESH_FOR_DOWNLOAD
                if not rel or (stale and not exact) or names is None:
                    rel, err = self.checker.check_now(entry, nightly)
                    if rel is None:
                        raise RuntimeError(err)
                if names in (ondisk.ALL_FILES, ondisk.ALL_WITH_EXTRAS) and nightly:
                    # Many projects have no separate development builds: the "nightly" channel is
                    # then just the newest release - the stable one. Don't keep it twice.
                    st = self.checker.store.get(entry.id, False)
                    stable_rel = (st or {}).get("rel")
                    if stable_rel is None or st["error"] or self.checker.clock() - st["fetched"] > FRESH_FOR_DOWNLOAD:
                        stable_rel, _ = self.checker.check_now(entry, False)
                    if stable_rel is not None and stable_rel.key == rel.key:
                        print(f"  {entry.name}: the newest {entry.nightly_label} release is the stable one "
                              f"({rel.version}) - nothing extra to download")
                        names = set()
                settings = self.backend.download_settings()
                if names in (ondisk.ALL_FILES, ondisk.ALL_WITH_EXTRAS):   # every build (worked out after the check)
                    names = plans.wanted_names(rel, settings, extras=names == ondisk.ALL_WITH_EXTRAS)
                elif names is None:                    # "update": whatever replaces old files
                    names = ondisk.outdated_names(entry, rel, ondisk.channel_records(entry, root, nightly), nightly)
                elif exact:
                    names = {n for n in names if any(a.name == n for a in rel.assets)}
                else:                                  # files picked from a possibly older listing
                    names = {n for n in names if any(a.name == n for a in rel.assets)} or \
                        self._remap(entry, rel, names, nightly)
                if not names:
                    status = "up to date"
                else:
                    print(f"\n== {entry.name}: {'unpacking' if exact else 'downloading'} {len(names)} file(s) ==")
                    # (files you already have that are current are skipped by process())
                    with T.COLLECTION_LOCK.hold(root):      # T.FolderBusy if the command line is busy here
                        if was_waiting:
                            self.activity.add(f"{job.title}: the collection is free again; starting")
                        self._settle_busy()
                        self._prepare(root)
                        before = ondisk.channel_records(entry, root, nightly)
                        status = T.process(entry.cfg, entry.base(root), T.ALL_OSES, T.LINUX_FORMATS,
                                           nightly, False, False, rel=rel, only=set(names),
                                           progress_cls=self.progress_class(job))
                        if _replaced(before, ondisk.channel_records(entry, root, nightly)):
                            job.replaced = ("older versions deleted" if T.POLICY["mode"] == "delete"
                                            else "older versions moved to _archive")
                    if exact and status == "up to date":
                        status = "unpacked"
            except Exception as e:
                err, busy = str(e), isinstance(e, T.FolderBusy)
                print(f"  !! {entry.name} failed: {err}")
                T.LOG.error(f"{entry.name}: {err}")
            flag = self.flags.pop(job_id, None)
            if status in ("updated", "up to date", "unpacked"):
                flag = None                          # finished before the button took effect
            if busy and not flag:                    # wait, and try again later
                with self.lock:
                    job.state, job.detail = "waiting", WAITING
                    if self.busy_since is None:
                        self.busy_since = time.time()
                    self.version += 1
                if not was_waiting:
                    self.activity.add(f"{job.title}: waiting, another copy of Emu Tracker is "
                                      f"working on the collection")
                timer = threading.Timer(self.retry_after, self._try_again, (job_id,))
                timer.daemon = True
                timer.start()
                return
            if flag:                                 # stopped by you, not the source's fault
                status, err = ("paused" if flag == "pause" else "cancelled"), ""
                if flag == "cancel":
                    self.discard_partial(job_id)
            elif root and not busy:
                with self.status_lock:
                    T.record_status(root, entry.cfg, nightly, status, err)
            if status == "failed" and not err:
                err = "a download failed (see the activity log)"
            self._set(job, status, err)
            self.backend.on_disk(fresh=True)
            self.backend.measure()

    # -- copied from Emu Tracker's desktop app (Worker._remap) --
    @staticmethod
    def _remap(entry, rel, names, nightly):
        """A file picked from an older listing: take the new file in the same slot / CPU."""
        out = set()
        for n in names:
            fake = T.Asset(n, "", T.detect_os(n, entry.cfg.get("default_os")) or "Other")
            slot = T.file_group(T.asset_rel_path(entry.cfg, fake, nightly), fake.os)
            for a in rel.assets:
                if T.file_group(T.asset_rel_path(entry.cfg, a, nightly), a.os) == slot \
                        and T.detect_cpu(a.name) == T.detect_cpu(n):
                    out.add(a.name)
                    break
        return out

    # -- copied from Emu Tracker's desktop app (bridge.make_progress_cls), adapted --
    def progress_class(self, job):
        """A drop-in for tracker.Progress that reports to the job's record, and stops the
        download when the job is paused (partial file kept, resumed later) or cancelled
        (partial file deleted)."""
        downloads, job_id = self, job.id

        def check():
            flag = downloads.flags.get(job_id)
            if flag == "pause":
                raise T.DownloadInterrupted("paused")
            if flag == "cancel":
                raise JobCancelled("cancelled")

        class WebProgress:
            def __init__(self, planned_sizes):
                self.lock, self.last = threading.Lock(), {}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def start(self, key, name, total, already=0):
                downloads.part_keys.setdefault(job_id, set()).add(key)
                check()
                with downloads.lock:
                    job.files[key] = {"name": name, "total": total or 0, "done": already, "ok": None}
                    self.last[key] = 0.0
                    downloads.version += 1

            def update(self, key, nbytes):
                check()
                with downloads.lock:
                    f = job.files.get(key)
                    if f is None:
                        return
                    f["done"] += nbytes
                    now = time.monotonic()
                    if now - self.last.get(key, 0.0) >= 0.25:
                        self.last[key] = now
                        downloads.version += 1

            def status(self, key, text):           # e.g. "verifying..."
                with downloads.lock:
                    f = job.files.get(key)
                    if f is not None:
                        f["note"] = text
                    downloads.version += 1

            def finish(self, key, ok=True):
                with downloads.lock:
                    f = job.files.get(key)
                    if f is not None:
                        f["ok"] = bool(ok)
                        if ok and f["total"]:
                            f["done"] = f["total"]
                    downloads.version += 1

            def print_above(self, text):
                print(text)
        return WebProgress
