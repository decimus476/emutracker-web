# SPDX-License-Identifier: GPL-3.0-or-later
"""Your own entries (build step 5): the Add window's check of a pasted link, Add and Remove.

A link is checked in the background with Emu Tracker's own rules (`T.identify_link`,
`T.source_problem`, `T.fetch_release`), like the desktop app's + Custom window, so a typo is
caught before anything is saved. Entries are saved where the desktop app and the command line
keep them (custom_emulators.json... in the collection, `T.add_custom_emulator` /
`T.save_custom`), under the collection lock.
"""

from __future__ import annotations

import itertools
import re
import secrets
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from emutracker import tracker as T

KEEP_FOR = 3600          # seconds a check is kept for Add
MAX_CHECKS = 50          # checks kept at once (the oldest go first)
MAX_LINKS = 20           # direct download links in one entry
# Words in a file name that stop a suggested name ("berg-emu-2.1-windows-x64.zip" -> Berg Emu)
_NAME_STOP = {"win", "win32", "win64", "windows", "linux", "mac", "macos", "osx", "android", "ios",
              "x64", "x86", "x86_64", "amd64", "arm64", "aarch64", "arm", "universal", "setup",
              "installer", "portable", "release", "latest", "nightly", "dev", "qt", "sdl"}


@dataclass
class Link:
    """One direct download link: its address, system (chosen or detected), file name, size."""
    url: str
    os: str = ""
    name: str = ""
    size: int = 0
    problem: str = ""


@dataclass
class Check:
    """One check of what was pasted in the Add window.
    state: checking / project (a project whose releases can be followed) / files (direct
    download links) / problem. A project recognised whose releases couldn't be read has
    state project and `unread` set (it can still be added: the desktop app's "add anyway")."""
    id: str
    kind: str
    link: str
    state: str = "checking"
    source: dict | None = None
    rel: object = None
    links: list = field(default_factory=list)
    problem: str = ""
    unread: str = ""
    # what was typed in the window, kept while it's checked again
    name: str = ""
    about: str = ""
    follow: bool = True
    version: str = ""
    when: float = 0.0

    @property
    def ready(self):
        return self.state in ("project", "files") and not any(l.problem for l in self.links)

    @property
    def site(self):
        s = self.source or {}
        src = s.get("source")
        if src == "github":
            return "GitHub", s["repo"], f"https://github.com/{s['repo']}"
        if src == "gitlab":
            host = s["host"].rstrip("/")
            return ("GitLab" if host == "https://gitlab.com" else f"GitLab ({_host(host)})"), s["repo"], f"{host}/{s['repo']}"
        if src == "forgejo":
            host = s["host"].rstrip("/")
            label = "Codeberg (Forgejo)" if host == "https://codeberg.org" else f"Forgejo / Gitea ({_host(host)})"
            return label, s["repo"], f"{host}/{s['repo']}"
        if src == "sourceforge":
            return "SourceForge", s["project"], f"https://sourceforge.net/projects/{s['project']}/"
        return "", "", ""

    @property
    def files(self):
        """The latest release's files: [(sorted as, name, size)], by system, extras last."""
        if not self.rel:
            return []
        out = []
        for a in self.rel.assets:
            what = f"Extra: {T.EXTRA_DIRS.get(a.extra, a.extra)}" if a.extra else a.os
            out.append((what, a.name, a.size))
        return sorted(out, key=lambda f: (bool(f[0].startswith("Extra")), f[0], f[1].lower()))


def _host(url):
    return urllib.parse.urlsplit(url).hostname or url


def sentence(text):
    text = str(text).strip()
    if not re.match(r"https?://", text):
        text = text[:1].upper() + text[1:]
    return text + ("" if text.endswith((".", "!", "?")) else ".")


def suggest_name(text):
    """A name from a project's or file's name: "berg-emu" -> "Berg Emu", "PCSX2" stays."""
    text = re.sub(r"(\.(tar|pkg))?\.[A-Za-z0-9]{1,9}$", "", text or "")
    words = []
    for w in re.split(r"[-_. ]+", text):
        if not w:
            continue
        if (re.search(r"\d", w) and words) or w.lower() in _NAME_STOP:
            break
        words.append(w)
    if not words:
        return ""
    if all(w.islower() for w in words):
        words = [w.capitalize() for w in words]
    name = " ".join(words)[:60].strip()
    return name if not T.name_problem(name) else ""


def listed_as(found):
    """The name of an entry (Emu Tracker's or your own) that already follows this project."""
    def norm(v):
        return str(v or "").lower().rstrip("/")
    keys = [k for k in ("repo", "project", "host") if k in found]
    for kind in T.CUSTOM_FILES:
        for cfg in T.table_for(kind).values():
            if cfg.get("source") == found.get("source") and all(norm(cfg.get(k)) == norm(found[k]) for k in keys):
                return cfg.get("name") or "another entry"
    return ""


class Checks:
    """The checks running or done, by id (kept for an hour, so Add can use the result)."""

    def __init__(self, clock=time.time, workers=2):
        self.clock = clock
        self.lock = threading.Lock()
        self.items: dict[str, Check] = {}
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix="own-check")
        self.futures = []
        self.counter = itertools.count(1)

    def get(self, check_id) -> Check | None:
        with self.lock:
            c = self.items.get(check_id or "")
            return c if c and self.clock() - c.when < KEEP_FOR else None

    def start(self, kind, link, rows=None, **typed) -> Check:
        """Check a pasted link (rows=None), or a list of direct download links
        [(url, chosen system or "")], in the background."""
        c = Check(id=secrets.token_urlsafe(12), kind=kind, link=link.strip(), when=self.clock(), **typed)
        with self.lock:
            for old in sorted(self.items.values(), key=lambda x: x.when)[:max(0, len(self.items) - MAX_CHECKS + 1)]:
                del self.items[old.id]
            self.items[c.id] = c
            self.futures = [f for f in self.futures if not f.done()]
            self.futures.append(self.pool.submit(self._run, c, rows))
        return c

    def wait(self, timeout=30):
        """Until every check started so far has finished (for the tests)."""
        with self.lock:
            futures = list(self.futures)
        for f in futures:
            f.result(timeout)

    def _run(self, c, rows):
        try:
            if rows is None:
                rows = self._identify(c)
            if rows is not None:
                self._files(c, rows)
        except Exception as e:                     # never leave the window checking
            c.state, c.problem = "problem", sentence(f"the check failed: {e}")

    @staticmethod
    def _identify(c):
        """A pasted link: a project (fills c) or a file (returns its row)."""
        if not c.link:
            c.state, c.problem = "problem", "Paste a link first."
            return None
        try:
            what, found = T.identify_link(c.link)
        except ValueError as e:
            c.state, c.problem = "problem", sentence(e)
            return None
        if what == "file":
            return [(found, "")]
        problem = T.source_problem(found)
        if problem:
            c.state, c.problem = "problem", sentence(problem)
            return None
        known = listed_as(found)
        if known:
            c.state, c.problem = "problem", f"That's already on the list as {known}: tick it on the Follow page."
            return None
        c.source = found
        suggested = not c.name
        if suggested:
            c.name = suggest_name((found.get("repo") or found.get("project") or "").rsplit("/", 1)[-1])
        try:
            rel = T.fetch_release(dict(found, name=c.name or "check"), False)
        except Exception as e:
            rel = None
            text = str(e)
            for prefix in (f"{found.get('repo') or found.get('project')}: ", f"{c.name}: "):
                text = text[len(prefix):] if text.startswith(prefix) else text
            c.unread = sentence(f"couldn't read its releases: {text}")
        if rel and suggested:                   # "mgba" -> "mGBA", as its files spell it
            for a in rel.assets:
                spelt = suggest_name(a.name)
                if spelt.lower() == c.name.lower():
                    c.name = spelt
                    break
        if not c.unread and (rel is None or not rel.assets):
            c.unread = "Found the project, but its latest release has no files to download."
        c.rel = rel
        c.state = "project"
        return None

    @staticmethod
    def _files(c, rows):
        """Direct download links: each must be a file (not a project or web page); its system
        is the one chosen, else read from its name."""
        links = []
        for url, os_name in rows[:MAX_LINKS]:
            url = url.strip()
            link = Link(url=url, os=os_name if os_name in T.ALL_OSES else "")
            links.append(link)
            if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
                link.problem = f"Not a web link: {url}"
                continue
            try:
                what, _found = T.identify_link(url, ask=False)
            except ValueError as e:
                link.problem = sentence(e)
                continue
            if what == "project":
                link.problem = ("That's a project page, not a download: paste it on its own in the "
                                "link field, so new releases are found by themselves.")
                continue
            link.name = urllib.parse.unquote(url.split("?")[0].rstrip("/").rsplit("/", 1)[-1])
            link.os = link.os or T.detect_os(link.name) or ""
        good = [l for l in links if not l.problem]
        if good:                                     # sizes and the servers' own file names
            try:
                rel = T.fetch_release({"name": c.name or "check", "source": "static",
                                       "urls": [{"url": l.url, "os": l.os or "Windows"} for l in good]}, False)
            except Exception:
                rel = None
            for l, a in zip(good, (rel.assets if rel else [])):
                l.name, l.size = a.name or l.name, a.size or 0
        if not c.name and good:
            c.name = suggest_name(good[0].name)
        c.links = links
        c.state = "files"


def entry_cfg(c: Check, name, about, version, systems_kind, os_choices):
    """The custom entry to save from a finished check and what was typed, or ValueError."""
    if c is None or c.state not in ("project", "files"):
        raise ValueError("Check the link first.")
    problem = T.name_problem(name)
    if problem:
        raise ValueError(sentence(problem))
    described = ({"systems": [s.strip() for s in about.split(",") if s.strip()][:50]}
                 if systems_kind == "emulator" else {"about": about.strip()[:200]})
    if c.state == "project":
        return {"name": name, **c.source, **described}
    urls = []
    for i, l in enumerate(c.links):
        if l.problem:
            raise ValueError("Remove the links with a problem first.")
        os_name = os_choices.get(i) or l.os
        if os_name not in T.ALL_OSES:
            raise ValueError(f"Pick the system for {l.name or l.url}.")
        urls.append({"url": l.url, "os": os_name})
    cfg = {"name": name, "source": "static", "urls": urls, **described}
    if version.strip():
        cfg["version"] = version.strip()[:40]
    return cfg
