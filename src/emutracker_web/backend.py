# SPDX-License-Identifier: GPL-3.0-or-later
"""Emu Tracker's backend as the web UI uses it: the collection's folders, the entries (the
emulator list plus your own entries), what you follow, and the disk space used.

Emu Tracker (`emutracker.tracker`, imported as T) keeps its state in module globals (the
lists, the folders, the GitHub token), so there is one Backend per process.

Nothing here writes to the collection (/data): it only reads manifests and folders. The web
UI's own files go in /config/web; Emu Tracker's cache and token in /config/emutracker...
(XDG_CONFIG_HOME=/config in the image).
"""

from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path

from emutracker import tracker as T

from .entry import Entry
from .settings import write_safely

# The three lists, in tab order: kind -> (the tab's address, its title)
KINDS = {"emulator": ("/", "Emulators"), "launcher": ("/launchers", "Launchers"),
         "tool": ("/tools", "Tools")}
CHANNELS = ("stable", "nightly", "both")
COLLECTIONS = ("normal", "hoard_lite", "hoard")
# What downloads use until the Follow and Settings pages (steps 4 and 6) save other choices
# in webui.json: the desktop app's defaults.
DOWNLOAD_DEFAULTS = {"oses": list(T.ALL_OSES), "formats": list(T.LINUX_FORMATS),
                     "cpu": list(T.CPU_TYPES), "keep_old": 3, "old_versions": "archive",
                     "collection": "normal", "unpack": False}
# The Follow page's choices: saved together in webui.json
FOLLOW_KEYS = ("follow", "oses", "formats", "cpu", "collection", "keep_old")
ON_DISK_EVERY = 30          # seconds: how long "what's in the collection" is reused


class Backend:
    """The collection and its entries. `settings` is emutracker_web.settings.Settings."""

    def __init__(self, settings, clock=time.time):
        self.settings, self.clock = settings, clock
        self.lock = threading.Lock()
        # The emulators folder (what Emu Tracker calls root); launchers/ and tools/ beside it.
        # Not created here: a missing folder just means nothing has been downloaded yet.
        self.root = T.set_folders(settings.data_dir)
        T.load_cached_definitions()          # the online list, as last downloaded
        self.token_source = T.load_github_token()
        self.custom = {}                     # your own entries: {kind: {key: cfg}}
        self._custom_seen = None             # their files' (size, time) when last read
        self.reload_custom()
        self._on_disk = (0.0, {})            # (when, {entry id: channel})
        self.usage = None                    # (current bytes, archived bytes, when) or None
        self.collection_usage = None         # the whole collection: (current, archived, free, when)
        self.measuring = False

    @property
    def webui_file(self) -> Path:
        return self.settings.web_dir / "webui.json"

    # -- the entries --
    def entries(self, kind):
        """Every entry of a kind ("emulator", "launcher", "tool"), sorted by name, your own
        entries last (as in the desktop app)."""
        self.reload_custom()
        table = T.table_for(kind)
        out = [Entry(kind, key, cfg) for key, cfg in list(table.items())]
        out.sort(key=lambda e: (bool(e.cfg.get("custom")), e.name.lower()))
        return out

    def entry(self, kind, key):
        cfg = T.table_for(kind).get(key) if kind in KINDS else None
        return Entry(kind, key, cfg) if cfg else None

    def webui(self) -> dict:
        """webui.json as a dict ({} if it's missing or damaged)."""
        try:
            data = json.loads(self.webui_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def download_settings(self) -> dict:
        """The choices downloads use: webui.json's, checked, else DOWNLOAD_DEFAULTS.
        oses: the operating systems "every build" covers; formats: Linux package types;
        cpu: CPU types; keep_old: old
        versions kept in each _archive folder (0 = all); old_versions: archive / delete;
        collection: normal / hoard_lite / hoard; unpack: unpack archives after download."""
        data, s = self.webui(), dict(DOWNLOAD_DEFAULTS)
        if isinstance(data.get("oses"), list):
            s["oses"] = [o for o in T.ALL_OSES if o in data["oses"]]
        if isinstance(data.get("formats"), list):     # a choice of every type gets types added since
            s["formats"] = T.saved_formats(data["formats"], data.get("formats_known"))
        if isinstance(data.get("cpu"), list) and any(c in T.CPU_TYPES for c in data["cpu"]):
            s["cpu"] = [c for c in T.CPU_TYPES if c in data["cpu"]]
        if isinstance(data.get("keep_old"), int) and not isinstance(data["keep_old"], bool) \
                and 0 <= data["keep_old"] <= 1000:
            s["keep_old"] = data["keep_old"]
        if data.get("old_versions") in ("archive", "delete"):
            s["old_versions"] = data["old_versions"]
        if data.get("collection") in COLLECTIONS:
            s["collection"] = data["collection"]
        if isinstance(data.get("unpack"), bool):
            s["unpack"] = data["unpack"]
        return s

    # -- your own entries --
    def _custom_stamp(self):
        out = []
        for kind in KINDS:
            try:
                st = (self.root / T.CUSTOM_FILES[kind]).stat()
                out.append((st.st_size, st.st_mtime_ns))
            except OSError:
                out.append(None)
        return out

    def reload_custom(self):
        """Read your own entries again if their files changed (the desktop app or the
        command line may add or remove some): entries gone from a file leave the list."""
        stamp = self._custom_stamp()
        with self.lock:
            if stamp == self._custom_seen:
                return
            for kind, entries in self.custom.items():
                table = T.table_for(kind)
                for key in entries:
                    if table.get(key, {}).get("custom"):
                        table.pop(key, None)
            self.custom = T.load_custom_emulators(self.root) if self.root.is_dir() else {}
            self._custom_seen = stamp

    def add_own(self, cfg, kind):
        """Save a new entry of your own (in the collection, under its lock). Returns its key;
        ValueError says what's wrong (a name in use...), T.FolderBusy if another copy of
        Emu Tracker is working on the collection."""
        with T.COLLECTION_LOCK.hold(self.root):
            key = T.add_custom_emulator(self.root, cfg, kind)
        self._custom_seen = None
        self.reload_custom()
        return key

    def remove_own(self, entry):
        """Take one of your own entries off the list (its files stay) and stop following it."""
        with T.COLLECTION_LOCK.hold(self.root):
            entries = dict(T.load_custom(self.root, entry.kind))
            entries.pop(entry.key, None)
            T.save_custom(self.root, entry.kind, entries)
        T.table_for(entry.kind).pop(entry.key, None)
        self._custom_seen = None
        self.reload_custom()
        follow = self.webui().get("follow")
        if isinstance(follow, dict) and entry.id in follow:
            follow.pop(entry.id)
            self.save_webui(follow=follow)

    def save_webui(self, **changes):
        """Set keys in webui.json, keeping the others (a temporary file swapped in)."""
        with self.lock:
            data = self.webui()
            data.update(changes)
            self.webui_file.parent.mkdir(parents=True, exist_ok=True)
            write_safely(self.webui_file, json.dumps(data, indent=2, sort_keys=True) + "\n")

    # -- what you follow --
    def follow_saved(self):
        """True once the Follow page has been saved (until then, what's on disk is followed)."""
        return isinstance(self.webui().get("follow"), dict)

    def followed(self):
        """{entry id: "stable" / "nightly" / "both"}. From webui.json once you have chosen
        (the Follow page); until then, what's already in the collection."""
        chosen = self.webui().get("follow")
        if isinstance(chosen, dict):
            return {eid: ch for eid, ch in chosen.items() if isinstance(eid, str) and ch in CHANNELS}
        return self.on_disk()

    def on_disk(self, fresh=False):
        """{entry id: channel} for every entry with files in the collection: the channels
        that have files (stable, nightly or both). Reused for ON_DISK_EVERY seconds."""
        with self.lock:
            when, found = self._on_disk
            if not fresh and self.clock() - when < ON_DISK_EVERY:
                return dict(found)
        found = {}
        for kind in KINDS:
            for e in self.entries(kind):
                manifest = T.load_manifest(e.folder(self.root))
                have = [ch for ch in ("stable", "nightly")
                        if manifest and T.channel_state(manifest, ch)["files"]]
                if have:
                    found[e.id] = "both" if len(have) == 2 else have[0]
        with self.lock:
            self._on_disk = (self.clock(), found)
        return dict(found)

    def followed_entries(self, kind=None):
        """[(entry, [nightly flags])] that you follow, of one kind or all, sorted like entries()."""
        follow = self.followed()
        out = []
        for k in ([kind] if kind else KINDS):
            for e in self.entries(k):
                if e.id in follow:
                    out.append((e, channels_of(e, follow[e.id])))
        return out

    # -- disk space --
    def measure(self):
        """Work out the space the followed entries use, in the background (a walk through
        every folder takes a moment on a big collection)."""
        with self.lock:
            if self.measuring:
                return
            self.measuring = True
        threading.Thread(target=self.measure_now, name="measure", daemon=True).start()

    def measure_now(self):
        current = archived = 0
        try:
            for e, _ in self.followed_entries():
                folder = e.folder(self.root)
                if folder.is_dir():
                    c, a = T.folder_usage(folder)
                    current, archived = current + c, archived + a
            self.usage = (current, archived, self.clock())
            # the whole collection, your own entries and ones you don't follow included
            current = archived = 0
            for base in T.all_folders(self.root, outermost=True):
                c, a = T.folder_usage(base)
                current, archived = current + c, archived + a
            try:
                free = shutil.disk_usage(self.settings.data_dir).free
            except OSError:
                free = None
            self.collection_usage = (current, archived, free, self.clock())
        finally:
            self.measuring = False


def channels_of(entry, channel):
    """The channels to show for a choice: [False] stable, [True] nightly / pre-release,
    [False, True] both. Entries without a nightly channel are always stable."""
    if not entry.nightly_ok:
        return [False]
    return {"nightly": [True], "both": [False, True]}.get(channel, [False])
