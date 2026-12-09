# SPDX-License-Identifier: GPL-3.0-or-later
"""Entry icons, fetched in the background and cached in /config/web/icons.

The rules are Emu Tracker's (its CLAUDE.md, "Emulator icons"): the entry's own "icon" link
first, else Flathub, a Forgejo repository's own picture or the website's favicon; never the
GitHub / Forgejo owner's profile picture. No icon found, or an "icon" of "": the page shows
the letter tile. A source with no icon is remembered for a week.

`Icons._icon_urls` and `_get` are copied from Emu Tracker's desktop app
(src/emutracker/app/worker.py, Worker._icon_urls and _get): keep them in step with the
originals. Instead of Qt's image check, only pictures of a known kind are kept (PNG, JPEG,
GIF, WebP, ICO, BMP: never SVG, which can carry scripts).
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from emutracker import tracker as T

from .settings import write_safely

ICON_TAG = "auto2"            # as in the desktop app: the sources _icon_urls tries now
NO_ICON_FOR = 7 * 86400       # a source without an icon is asked again after a week
RETRY_AFTER = 3600            # after a network problem: tried again an hour later


def image_type(data: bytes) -> str:
    """The picture's media type from its first bytes, or "" if it isn't one we serve."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"\x00\x00\x01\x00"):
        return "image/x-icon"
    if data.startswith(b"BM"):
        return "image/bmp"
    return ""


class Icons:
    def __init__(self, folder, clock=time.time, workers=4):
        self.folder, self.clock = folder, clock
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix="icon")
        self.lock = threading.Lock()
        self.pending = set()
        self.futures = []
        self.failed = {}              # entry id -> when a network problem stopped its fetch

    def _paths(self, entry):
        path = self.folder / (re.sub(r"[^\w.-]", "_", entry.id) + ".img")
        return path, path.with_suffix(".none"), path.with_suffix(".src")

    def cached(self, entry):
        """(the icon's bytes, its media type) if it's in the cache, else None. An icon not
        looked for yet (or not for a week) is fetched in the background: ask again later."""
        want = entry.cfg.get("icon")
        if want == "":
            return None
        tag = want or ICON_TAG
        path, miss, src = self._paths(entry)
        try:
            cached_tag = src.read_text(encoding="utf-8").strip()
        except OSError:
            cached_tag = ""
        if cached_tag == tag:
            try:
                data = path.read_bytes()
                kind = image_type(data)
                if kind:
                    return data, kind
            except OSError:
                pass
            try:
                if self.clock() - miss.stat().st_mtime < NO_ICON_FOR:
                    return None
            except OSError:
                pass
        with self.lock:
            if self.clock() - self.failed.get(entry.id, -RETRY_AFTER) < RETRY_AFTER:
                return None
        self.fetch(entry, tag)
        return None

    def has(self, entry):
        return self.cached(entry) is not None

    def busy(self):
        with self.lock:
            return bool(self.pending)

    def fetch(self, entry, tag):
        with self.lock:
            if entry.id in self.pending:
                return
            self.pending.add(entry.id)
            self.futures = [f for f in self.futures if not f.done()]
            self.futures.append(self.pool.submit(self._fetch, entry, tag))

    def wait(self, timeout=30):
        with self.lock:
            futures = list(self.futures)
        for f in futures:
            f.result(timeout)

    def _fetch(self, entry, tag):
        """Try each possible source in turn; save what's found (or that nothing was)."""
        try:
            data, transient = b"", False
            for url in self._icon_urls(entry.cfg):
                try:
                    data = _get(url() if callable(url) else url, 4_000_000, plain_ua=True)
                except urllib.error.HTTPError:
                    data = b""                       # e.g. 404: there really is nothing there
                except Exception:
                    data, transient = b"", True      # offline / timeout: try again later
                if data and image_type(data):
                    break
                data = b""
            path, miss, src = self._paths(entry)
            self.folder.mkdir(parents=True, exist_ok=True)
            if data:
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(data)
                tmp.replace(path)
                miss.unlink(missing_ok=True)
                write_safely(src, tag)
            elif not transient:
                path.unlink(missing_ok=True)
                miss.touch()
                write_safely(src, tag)
            else:
                with self.lock:
                    self.failed[entry.id] = self.clock()
        except OSError:
            pass
        finally:
            with self.lock:
                self.pending.discard(entry.id)

    # -- copied from Emu Tracker's desktop app (Worker._icon_urls) --
    @staticmethod
    def _icon_urls(cfg):
        """Where an entry's icon may come from, best first: its own "icon" link, else Flathub,
        a Forgejo repository's own picture, or the website's favicon. Not the GitHub / Forgejo
        owner's profile picture: that's a person or organisation, often not the project. Some
        are functions, called only when needed (they cost a request)."""
        if cfg.get("icon"):
            return [cfg["icon"]]
        urls = []
        if cfg.get("flathub"):
            def flathub(app=cfg["flathub"]):
                info = json.loads(_get(f"https://flathub.org/api/v2/appstream/{app}", 2_000_000))
                return info.get("icon") or ""
            urls.append(flathub)
        repo = cfg.get("repo") or (cfg.get("repos") or [""])[0]
        if cfg.get("source") == "forgejo":
            def forgejo(host=cfg["host"].rstrip("/"), repo=repo):
                info = json.loads(_get(f"{host}/api/v1/repos/{repo}", 2_000_000))
                return info.get("avatar_url") or ""        # the repository's picture, if it has one
            urls.append(forgejo)
        elif cfg.get("source") not in ("static", "sourceforge", "github", "nightly_link"):
            page = T.release_page(cfg)
            if page:
                u = urllib.parse.urlsplit(page)
                urls.append(f"{u.scheme}://{u.netloc}/favicon.ico")
        return urls


# -- copied from Emu Tracker's desktop app (app/worker.py, _get) --
def _get(url, limit, plain_ua=False):
    """Download up to `limit` bytes (https only). plain_ua: identify as a script rather
    than a browser - some forges answer browser user agents with a bot-check page."""
    if not url.startswith("https://"):
        raise ValueError("https only")
    req = urllib.request.Request(url, headers={"User-Agent": T.PLAIN_UA if plain_ua else T.UA})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read(limit)
