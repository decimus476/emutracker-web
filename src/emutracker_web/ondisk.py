# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 The Emu Tracker authors
"""What's on disk compared with the latest release.

Copied from Emu Tracker (src/emutracker/app/ondisk.py); only the import of the backend
changed. Keep it in step with the original (CLAUDE.md, "Copied from Emu Tracker")."""
from __future__ import annotations

from emutracker import tracker as T  # noqa: E402


# --------------------------------------------------------------------------
# What's on disk vs. the latest release
# --------------------------------------------------------------------------
def channel_records(entry, root, nightly):
    if not root:
        return {}
    manifest = T.load_manifest(entry.folder(root))
    return T.channel_state(manifest, "nightly" if nightly else "stable")["files"]


def _current(rec, rel, a=None):
    sigs = {a.sig} if a is not None else {x.sig for x in rel.assets}
    return rec.get("key") == rel.key or (rec.get("sig") and rec.get("sig") in sigs - {""})


def asset_state(entry, rel, a, records, root, nightly):
    """("have", version) / ("old", version) / ("", "") for one file of the latest release."""
    rp = T.asset_rel_path(entry.cfg, a, nightly)
    rec = records.get(rp)
    if rec and (entry.folder(root) / rp).exists() and _current(rec, rel, a):
        return "have", rec.get("version", "")
    slot, cpu = T.file_group(rp, a.os), T.detect_cpu(a.name)
    for p, r in records.items():
        if T.file_group(p, T.record_os(p, r)) == slot and not _current(r, rel) \
                and T.detect_cpu(p.rsplit("/", 1)[-1]) == cpu:
            return "old", r.get("version", "")
    return "", ""


ALL_FILES = "*all*"          # queue "names" meaning: every build of the latest release
ALL_WITH_EXTRAS = "*all+extras*"   # ... plus the extra files (data hoard mode)


def all_file_names(rel, oses, extras=False):
    """Every build of a release for these operating systems. extras: also the extra files
    (source code, debug symbols, checksums...), including ones not tied to an OS."""
    return {a.name for a in rel.assets
            if (a.os in oses and (extras or not a.extra)) or (extras and a.extra and a.os == "Other")}


def outdated_names(entry, rel, records, nightly):
    """Files of the latest release that replace older files on disk (one per old file)."""
    names = set()
    for rp, rec in records.items():
        if _current(rec, rel):
            continue
        os_name = T.record_os(rp, rec)
        slot = T.file_group(rp, os_name)
        cands = [a for a in rel.assets
                 if a.os == os_name and T.file_group(T.asset_rel_path(entry.cfg, a, nightly), a.os) == slot]
        if not cands:
            continue
        old_name = rp.rsplit("/", 1)[-1]
        old_cpu, old_ext = T.detect_cpu(old_name), old_name.lower().rsplit(".", 1)[-1]

        def score(a):
            return ((T.asset_rel_path(entry.cfg, a, nightly) == rp) * 4
                    + (T.detect_cpu(a.name) == old_cpu) * 2
                    + (a.name.lower().rsplit(".", 1)[-1] == old_ext))
        names.add(max(cands, key=score).name)
    return names
