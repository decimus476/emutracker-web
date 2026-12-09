# SPDX-License-Identifier: GPL-3.0-or-later
"""The Files panel: where an entry's files are in the collection, its current files (per
channel, from its manifest.json) and the older versions in its _archive folders. Each has
Download (a copy to this computer) and Delete (from the server, asking first); Delete all
files deletes the lot.

The listing is Emu Tracker's own (T.stored_files, 1.9.0+), shared with the desktop app's Files
window and the command line's --delete-files. Only files it shows can be downloaded or
deleted: the routes look the path up in it, so a made-up path can't reach anything else on
the server. Deleting goes through T.delete_file / T.delete_all, which take the collection
lock (FolderBusy if the desktop app or the command line has it) and keep manifest.json and
the checksum lists in step.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from emutracker import tracker as T


@dataclass
class Listing:
    where: str                                    # emulators/PCSX2 (or the full path)
    on_server: str = ""                           # the same on an Unraid server, when known
    current: list = field(default_factory=list)   # [(label, [StoredFile])], one per channel with files
    older: list = field(default_factory=list)     # [(version, [StoredFile])], newest first
    exists: bool = False
    stored: object = None                         # T.stored_files' answer: .files, .size

    @property
    def empty(self):
        return not self.current and not self.older


def channel_label(entry, channel) -> str:
    return "Current version" if channel == "stable" else f"Current {entry.nightly_label} build"


def listing(entry, root, data_dir, on_server=None) -> Listing:
    folder = entry.folder(root)
    try:
        where = folder.relative_to(data_dir).as_posix()
    except ValueError:
        where = str(folder)                       # a kind with a folder of its own
    out = Listing(where=where, exists=folder.is_dir())
    if on_server and str(data_dir) in on_server and not where.startswith("/"):
        out.on_server = on_server[str(data_dir)].rstrip("/") + "/" + where
    stored = T.stored_files(folder)
    out.stored = stored
    out.current = [(channel_label(entry, ch), files) for ch, files in stored.current]
    out.older = [(version or "unknown version", files) for version, files in stored.older]
    return out


def lookup(entry, root, path: str):
    """The file (T.stored_files' StoredFile) at `path`, as the listing gives it, or None."""
    if entry is None or not path or "\\" in path or os.path.isabs(path):
        return None
    return next((f for f in T.stored_files(entry.folder(root)).files if f.path == path), None)


def find(entry, root, path: str):
    """The file at `path` if the listing shows it and it can be downloaded (not an unpacked
    folder), else None."""
    f = lookup(entry, root, path)
    if f is None or f.folder:
        return None
    p = Path(entry.folder(root)) / f.path
    return p if p.is_file() else None
