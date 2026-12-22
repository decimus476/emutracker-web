# SPDX-License-Identifier: GPL-3.0-or-later
"""What Update, Download and Update all mean in jobs, and what they will download (for the
question asked first). As in the desktop app (window.py: queue_update, download_all,
channels_for, download_estimate):

  Update      the newer versions of the files you have, per channel you follow that has
              files ("update what I have": names None).
  Download    every build of the latest release for the operating systems chosen (an entry
              with nothing on disk yet), per channel you follow.
  Download all  Download for everything you follow on one tab (emulators, launchers or
              tools) that has nothing on disk yet, per channel.
  Update all  Update for everything you follow that has files. In the data hoard modes
              (collection hoard_lite / hoard) a collection is kept complete instead: every
              build, stable and nightly, (hoard) plus extras.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from emutracker import tracker as T

from . import ondisk


@dataclass
class Step:
    entry: object
    nightly: bool
    names: object            # None = update what I have; ondisk.ALL_FILES / ALL_WITH_EXTRAS
    label: str
    have: str = ""           # versions on disk
    to: str = ""             # the latest version, if known
    files: int = 0
    size: int = 0
    unsized: int = 0         # files whose size the site doesn't publish
    known: bool = True       # False: not checked yet, so the files aren't known

    @property
    def title(self):
        return self.entry.name + (f" ({self.entry.nightly_label})" if self.nightly else "")


def hoarding(settings):
    return settings["collection"] != "normal"


def all_marker(settings):
    return ondisk.ALL_WITH_EXTRAS if settings["collection"] == "hoard" else ondisk.ALL_FILES


CHOICES_LOCK = threading.RLock()     # T.SETTINGS is shared: one thread sets and uses it at a time


def apply_choices(settings):
    """Emu Tracker's own settings for the choices that decide which files are wanted: CPU
    types, and in a data hoard the extra files (source code, debug symbols, RetroArch
    cores...). Set before picking files and before each download, always from webui.json.
    Pages, checks and downloads run in threads of their own: hold CHOICES_LOCK while setting
    and using them (wanted_names does)."""
    hoard = settings["collection"] == "hoard"
    with CHOICES_LOCK:
        T.SETTINGS.update(cpu=list(settings["cpu"]), extras=list(T.EXTRA_TYPES) if hoard else [],
                          retroarch_cores=hoard)


def wanted_names(rel, settings, extras=False):
    """The files of a release that "every build" means with the Follow page's choices:
    its OSes, Linux formats and CPU types, by the command line's rules (T.choose_files: a
    system with no build for your CPU types gets the builds it has, unless
    part of the release couldn't be read). Extras only with extras=True (data hoard)."""
    with CHOICES_LOCK:                   # another thread could change them in between
        apply_choices(dict(settings, collection="hoard" if extras else "normal"))
        why, _, _ = T.choose_files(rel.assets, list(settings["oses"]), list(settings["formats"]),
                                    rel.partial)
    return {a.name for a in rel.assets if not why.get(id(a))}


def channels_for(entry, channels, settings):
    """The channels Download covers: the ones you follow, or (data hoard) stable + nightly /
    pre-release where the source has one."""
    if hoarding(settings):
        return [False] + ([True] if entry.nightly_ok else [])
    return channels


def _fill(step, backend, store, settings):
    """How many files the step downloads and their size, from the last check."""
    cached = store.get(step.entry.id, step.nightly)
    rel = cached and cached["rel"]
    records = ondisk.channel_records(step.entry, backend.root, step.nightly)
    step.have = ", ".join(sorted({r.get("version") or "?" for r in records.values()}))
    if not rel:
        # (nothing to fetch for a retired entry or a manual download, and there never will be)
        step.known = bool(step.entry.cfg.get("retired") or step.entry.cfg.get("manual"))
        return step
    step.to = rel.version
    if step.names is None:
        names = ondisk.outdated_names(step.entry, rel, records, step.nightly)
    else:
        names = wanted_names(rel, settings, extras=step.names == ondisk.ALL_WITH_EXTRAS)
    todo = [a for a in rel.assets if a.name in names
            and ondisk.asset_state(step.entry, rel, a, records, backend.root, step.nightly)[0] != "have"]
    step.files, step.size = len(todo), sum(a.size or 0 for a in todo)
    step.unsized = sum(1 for a in todo if not a.size)
    return step


def download(backend, store, settings, entry, channels):
    """Download for one entry: every build, per channel."""
    marker = all_marker(settings)
    return [_fill(Step(entry, n, marker,
                       "all builds" + (f" ({entry.nightly_label})" if n else "")
                       + (" + extras" if marker == ondisk.ALL_WITH_EXTRAS else "")),
                  backend, store, settings)
            for n in channels_for(entry, channels, settings)]


def update(backend, store, settings, pairs):
    """Update for [(entry, channels)]: the channels that have files on disk. In a data
    hoard, Download (everything the collection should hold) instead."""
    if hoarding(settings):
        return [s for e, chans in pairs for s in download(backend, store, settings, e, chans)]
    return [_fill(Step(e, n, None, "update to latest" + (f" ({e.nightly_label})" if n else "")),
                  backend, store, settings)
            for e, chans in pairs for n in chans
            if ondisk.channel_records(e, backend.root, n)]


def download_missing(backend, store, settings, pairs):
    """Download all (one tab): Download for every channel you follow that has nothing on
    disk yet - what Update all doesn't cover, as it only brings what you have up to date."""
    return [s for e, chans in pairs for s in download(backend, store, settings, e, chans)
            if not ondisk.channel_records(e, backend.root, s.nightly)]


def waiting(steps):
    """The steps that will download something (or might: not checked yet)."""
    return [s for s in steps if s.files or not s.known]


def summary(steps):
    """(files, bytes, files without a size, releases not checked yet)"""
    return (sum(s.files for s in steps), sum(s.size for s in steps),
            sum(s.unsized for s in steps), sum(not s.known for s in steps))


def human(n):
    return T.human(n)
