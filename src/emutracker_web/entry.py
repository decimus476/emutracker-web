# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 The Emu Tracker authors
"""Entry: one emulator, launcher or tool as the app sees it.

Copied from Emu Tracker (src/emutracker/app/entry.py); only the import of the backend
changed. Keep it in step with the original (CLAUDE.md, "Copied from Emu Tracker")."""
from __future__ import annotations

from emutracker import tracker as T  # noqa: E402


# --------------------------------------------------------------------------
# One emulator, launcher or tool
# --------------------------------------------------------------------------
class Entry:
    """One emulator, launcher or tool as the app sees it: its kind ("emulator" / "launcher"
    / "tool"), key and definition (cfg, from tracker), plus helpers for its name, folders
    and search text."""
    def __init__(self, kind, key, cfg):
        self.kind, self.key, self.cfg = kind, key, cfg
        self.id = f"{kind}:{key}"

    @property
    def name(self):
        return self.cfg["name"]

    def base(self, root):
        """The folder its own folder goes in: emulators/, launchers/ or tools/."""
        return T.folder_of(root, self.kind)

    def folder(self, root):
        return self.base(root) / self.name

    @property
    def nightly_ok(self):
        return self.cfg.get("source") in T.NIGHTLY_SOURCES and not self.cfg.get("retired") \
            and not self.cfg.get("manual")

    @property
    def nightly_label(self):
        return self.cfg.get("nightly_label", "nightly")

    @property
    def subtitle(self):
        if self.kind != "emulator":          # launchers and tools describe themselves
            return f"{self.cfg.get('about', '')}  -  {self.cfg.get('platforms', '')}".strip(" -") \
                or f"custom {T.CUSTOM_WHAT[self.kind]}"
        return ", ".join(self.cfg.get("systems") or []) or "custom emulator"

    def search_text(self):
        return " ".join([self.name, self.key, self.subtitle, self.cfg.get("note", "")]).lower()
