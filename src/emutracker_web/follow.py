# SPDX-License-Identifier: GPL-3.0-or-later
"""The Follow page: what you follow (and each entry's channel), the systems to download for,
Linux formats, CPU types, the collection mode and old versions to keep - all saved together
in webui.json. Until it's saved, the dashboard follows what's already in the collection.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from emutracker import tracker as T

from .backend import CHANNELS, COLLECTIONS, KINDS

FORMAT_LABELS = {"appimage": "AppImage", "deb": ".deb", "rpm": ".rpm", "arch": "Arch packages",
                 "flatpak": "Flatpak", "archive": "Archives"}
FORMAT_HELP = {"appimage": "One portable file that runs on most distros",
               "deb": "Packages for Debian, Ubuntu, Mint…",
               "rpm": "Packages for Fedora, openSUSE…",
               "arch": "Packages for Arch, CachyOS, EndeavourOS, Manjaro… (.pkg.tar.zst)",
               "flatpak": "Flathub installers (.flatpakref)",
               "archive": "tar / zip archives and plain programs (portable builds)"}
CPU_LABELS = {"x64": "x86-64", "arm64": "ARM64", "x86": "x86 32-bit", "arm32": "ARM 32-bit"}
CPU_HELP = {"x64": "64-bit Intel / AMD: most PCs and Intel Macs",
            "arm64": "64-bit ARM: Apple Silicon Macs, Snapdragon PCs, Raspberry Pi 4 / 5",
            "x86": "32-bit Intel / AMD: old PCs",
            "arm32": "32-bit ARM: older Raspberry Pi and similar boards"}
OS_HELP = {"Android": "Android apps (.apk)", "iOS": "iOS apps (.ipa, to sideload)"}
COLLECTION_TEXT = {"normal": ("Normal", "each project's chosen channel"),
                   "hoard_lite": ("Hoard lite", "stable and nightly for everything"),
                   "hoard": ("Hoard", "both channels plus extras (source code, debug files…)")}
KEEP_MAX = 1000


@dataclass
class Choices:
    """What the page shows and saves. follow: {entry id: "stable" / "nightly" / "both"}."""
    follow: dict
    oses: list
    formats: list
    cpu: list
    collection: str
    keep_old: int
    errors: list = field(default_factory=list)


@dataclass
class Row:
    entry: object
    on: bool
    channel: str             # stable / nightly / both
    status: str = ""         # a tag class: ok, quiet, archived, retired, manual ("" = not checked)
    tag: str = ""
    tag_title: str = ""

    @property
    def nightly_name(self):
        return self.entry.nightly_label.capitalize()


def current(backend) -> Choices:
    s = backend.download_settings()
    return Choices(follow=backend.followed(), oses=s["oses"], formats=s["formats"], cpu=s["cpu"],
                   collection=s["collection"], keep_old=s["keep_old"])


def from_form(backend, form) -> Choices:
    """The submitted page, checked. Unknown entries and options are dropped; problems that
    need you are listed in .errors (and nothing is saved)."""
    known = {e.id: e for kind in KINDS for e in backend.entries(kind)}
    follow = {}
    for eid in form.getlist("follow"):
        entry = known.get(eid)
        if entry is None:
            continue
        channel = form.get("ch:" + eid, "stable")
        if channel not in CHANNELS or not entry.nightly_ok:
            channel = "stable"
        follow[eid] = channel
    # Entries no longer in the list (a removed own entry, the online list changing) keep
    # their choice, so they come back as they were.
    saved = backend.webui().get("follow")
    if isinstance(saved, dict):
        for eid, channel in saved.items():
            if eid not in known and channel in CHANNELS:
                follow[eid] = channel
    oses = [o for o in T.ALL_OSES if o in form.getlist("os")]
    formats = [f for f in T.LINUX_FORMATS if f in form.getlist("format")]
    cpu = [c for c in T.CPU_TYPES if c in form.getlist("cpu")]
    collection = form.get("collection", "normal")
    if collection not in COLLECTIONS:
        collection = "normal"
    errors, keep_text = [], (form.get("keep_old") or "").strip()
    try:
        keep_old = int(keep_text)
        if not 0 <= keep_old <= KEEP_MAX:
            raise ValueError
    except ValueError:
        keep_old = backend.download_settings()["keep_old"]
        errors.append(f"Keep old versions: a whole number from 0 (keep all) to {KEEP_MAX}.")
    if not oses:
        errors.append("Choose at least one system to download for.")
    if "Linux" in oses and not formats:
        errors.append("Choose at least one Linux format, or untick Linux.")
    if not cpu:
        errors.append("Choose at least one CPU type.")
    return Choices(follow, oses, formats, cpu, collection, keep_old, errors)


def save(backend, choices: Choices):
    backend.save_webui(follow=choices.follow, oses=choices.oses, formats=choices.formats,
                       formats_known=list(T.LINUX_FORMATS),   # the types there were (T.saved_formats)
                       cpu=choices.cpu, collection=choices.collection, keep_old=choices.keep_old)


def status(checker, entry):
    """(tag class, label, hover text) from what's known without asking the internet: the
    list's own notes and the last release check, if there was one - or that it's being
    checked, or that the last check failed."""
    if entry.cfg.get("retired"):
        return "retired", "Retired", f"No longer available: {entry.cfg['retired']}"
    if entry.cfg.get("manual"):
        return "manual", "Manual", f"Manual download: {entry.cfg['manual']}"
    if checker.project(entry.id).get("archived"):
        return "archived", "ARCHIVED", "The project's repository is archived: no new releases."
    dates, checked, problem = [], False, ""
    for nightly in (False, True):
        cached = checker.store.get(entry.id, nightly)
        if cached and cached["rel"]:
            checked = True
            if cached["rel"].date:
                dates.append(cached["rel"].date)
        elif checker.failed(cached) and not nightly:
            problem = cached["error"]
    if checker.busy(entry.id) and not checked:
        return "checking", "Checking…", "Looking for its latest release"
    age = T.days_since(max(dates)) if dates else None
    if age is not None and age > T.INACTIVE_DAYS:
        return "quiet", f"QUIET {age // 365}Y+", f"No new release since {max(dates)}."
    if checked:
        return "ok", "Active", f"Latest release {max(dates)}" if dates else ""
    if problem:
        return "failed", "Couldn't check", f"{problem} (tried again in a few minutes)"
    return "", "", ""


def statuses(backend, checker, kind):
    """{row id: [tag class, label, hover text]} for every entry of a kind (the page updates
    its Status column with these while checks are running)."""
    return {f"f-{e.kind}-{e.key}": list(status(checker, e)) for e in backend.entries(kind)}


def rows(backend, checker, choices: Choices, kind):
    out = []
    for e in backend.entries(kind):
        channel = choices.follow.get(e.id)
        r = Row(entry=e, on=channel is not None,
                channel=channel if channel in CHANNELS and e.nightly_ok else "stable")
        r.status, r.tag, r.tag_title = status(checker, e)
        out.append(r)
    return out


def context(backend, checker, choices: Choices):
    """Everything follow.html needs."""
    tables = []
    for kind, (_, title) in KINDS.items():
        rs = rows(backend, checker, choices, kind)
        tables.append({"kind": kind, "title": title, "rows": rs,
                       "followed": sum(r.on for r in rs)})
    return dict(choices=choices, tables=tables, saved_before=backend.follow_saved(),
                oses=T.ALL_OSES, os_help=OS_HELP,
                formats=FORMAT_LABELS, format_help=FORMAT_HELP,
                cpus=CPU_LABELS, cpu_help=CPU_HELP, collections=COLLECTION_TEXT)
