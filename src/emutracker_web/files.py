# SPDX-License-Identifier: GPL-3.0-or-later
"""The Files panel (build step 7): where an entry's files are in the collection, its current
files (per channel, from its manifest.json) and the older versions in its _archive folders,
each with Download (a copy to this computer; nothing on the server changes).

Only files this listing shows can be downloaded: the download route looks the path up here
(`find`), so a made-up path can't reach anything else on the server.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from emutracker import tracker as T

ARCHIVE = "_archive"


@dataclass
class File:
    path: str                # from the entry's folder, with "/" (what Download asks for)
    name: str                # what's shown
    size: int = 0
    version: str = ""
    folder: bool = False     # an unpacked folder: shown, not downloadable


@dataclass
class Listing:
    where: str                                    # emulators/PCSX2 (or the full path)
    on_server: str = ""                           # the same on an Unraid server, when known
    current: list = field(default_factory=list)   # [(label, [File])], one per channel with files
    older: list = field(default_factory=list)     # [(version, [File])], newest first
    exists: bool = False

    @property
    def empty(self):
        return not self.current and not self.older


def _size(p: Path) -> int:
    try:
        return T.path_size(p) if p.is_dir() else p.stat().st_size
    except OSError:
        return 0


def _inside(folder: Path, p: Path) -> bool:
    """p is a real file or folder inside folder, not a link leading somewhere else."""
    try:
        return not p.is_symlink() and p.resolve().is_relative_to(folder.resolve())
    except (OSError, ValueError):
        return False


def listing(entry, root, data_dir, on_server=None) -> Listing:
    folder = entry.folder(root)
    try:
        where = folder.relative_to(data_dir).as_posix()
    except ValueError:
        where = str(folder)                       # a kind with a folder of its own
    out = Listing(where=where, exists=folder.is_dir())
    if on_server and str(data_dir) in on_server and not where.startswith("/"):
        out.on_server = on_server[str(data_dir)].rstrip("/") + "/" + where
    if not out.exists:
        return out

    manifest = T.load_manifest(folder)
    for channel in ("stable", "nightly"):
        files = []
        for rp, rec in sorted(T.channel_state(manifest, channel)["files"].items()):
            p = folder / rp
            if not p.exists() or not _inside(folder, p):
                continue
            files.append(File(path=rp, name=rp, size=_size(p), version=rec.get("version", ""),
                              folder=p.is_dir()))
        if files:
            label = "Current version" if channel == "stable" else \
                f"Current {entry.nightly_label} build"
            out.current.append((label, files))

    versions = {}                                 # version -> ([File], newest time)
    for arch in folder.rglob(ARCHIVE):
        if not arch.is_dir() or not _inside(folder, arch):
            continue
        for p in arch.iterdir():
            if p.name == T.ARCHIVE_SUMS or not _inside(folder, p):
                continue
            version, _, name = p.name.partition("__")
            if not name:
                version, name = "", p.name
            sub = arch.parent.relative_to(folder).as_posix()
            shown = name if sub == "." else f"{sub}/{name}"
            try:
                when = p.lstat().st_mtime
            except OSError:
                continue
            files, newest = versions.get(version, ([], 0))
            files.append(File(path=p.relative_to(folder).as_posix(), name=shown, size=_size(p),
                              version=version, folder=p.is_dir()))
            versions[version] = (files, max(newest, when))
    for version, (files, _) in sorted(versions.items(), key=lambda v: v[1][1], reverse=True):
        out.older.append((version or "unknown version", sorted(files, key=lambda f: f.name)))
    return out


def find(entry, root, path: str):
    """The file at `path` (as the listing gives it) if the listing shows it and it can be
    downloaded, else None."""
    if not path or "\\" in path or os.path.isabs(path):
        return None
    folder = entry.folder(root)
    if not folder.is_dir():
        return None
    shown = listing(entry, root, folder)
    for _, files in shown.current + shown.older:
        for f in files:
            if f.path == path and not f.folder:
                p = folder / f.path
                return p if p.is_file() and _inside(folder, p) else None
    return None
