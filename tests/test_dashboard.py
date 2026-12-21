# SPDX-License-Identifier: GPL-3.0-or-later
"""The dashboard (build step 2): what you follow, the tiles and their status, search and
filters, Check now / Retry, release notes, icons - offline, with fake releases."""

import _env  # noqa: F401  (first: paths and throwaway folders)

import json
import os
import re
import time
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from emutracker import tracker as T
from emutracker_web import icons as icons_mod
from emutracker_web import dashboard, notes
from emutracker_web.entry import Entry
from emutracker_web.app import create_app
from emutracker_web.releases import RECHECK_AFTER
from emutracker_web.settings import Settings

ORIGIN = {"Origin": "http://testserver"}
BOARD = {"HX-Request": "true", "HX-Target": "board"}
DAY = 86400


class Clock:
    def __init__(self):
        self.now = 2_000_000_000.0          # 2033: dates from 2026 are a few years old

    def __call__(self):
        return self.now


def release(version="v2.0", key=None, date="2033-05-01", notes_text="", assets=None, url=""):
    assets = assets if assets is not None else [
        T.Asset(f"app-{version}-windows-x64.7z", f"https://example.org/{version}.7z", "Windows")]
    return T.Release(version, key or f"key-{version}", assets, notes=notes_text, date=date, url=url)


class Fetcher:
    """Stands in for T.fetch_release: {(entry name, nightly): Release or Exception}."""

    def __init__(self):
        self.answers, self.calls = {}, []

    def __call__(self, cfg, nightly):
        self.calls.append((cfg["name"], nightly))
        answer = self.answers.get((cfg["name"], nightly))
        if isinstance(answer, Exception):
            raise answer
        return answer if answer is not None else release()


class CollectionCase(unittest.TestCase):
    """A throwaway collection and config, release checks faked, and helpers (no tests)."""

    def setUp(self):
        folder = _env.temp_dir()
        self.data, self.config = folder / "data", folder / "config"
        self.clock = Clock()
        self.fetch = Fetcher()
        patches = [mock.patch.object(T, "fetch_release", self.fetch),
                   mock.patch.object(T, "project_archived", return_value=False),
                   mock.patch.object(icons_mod, "_get", side_effect=OSError("offline in tests"))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    # -- helpers --
    def start(self):
        settings = Settings(user="admin", password="secret", data_dir=self.data,
                            config_dir=self.config)
        self.app = create_app(settings, clock=self.clock)
        self.client = TestClient(self.app, base_url="http://testserver", follow_redirects=False)
        r = self.client.post("/signin", data={"username": "admin", "password": "secret"},
                             headers=ORIGIN)
        self.assertEqual(r.status_code, 303)
        return self.client

    def wait(self):
        self.app.state.checker.wait()
        self.app.state.icons.wait()

    def have(self, key, kind="emulator", stable=None, nightly=None):
        """Put an entry's manifest in the collection: {relative path: version} per channel."""
        name = T.table_for(kind)[key]["name"]
        base = {"emulator": self.data / "emulators", "launcher": self.data / "launchers",
                "tool": self.data / "tools"}[kind]
        folder = base / name
        folder.mkdir(parents=True, exist_ok=True)
        manifest = {}
        for channel, files in (("stable", stable), ("nightly", nightly)):
            if files:
                manifest[channel] = {"files": {rp: {"key": f"key-{v}", "version": v}
                                               for rp, v in files.items()}}
                for rp in files:
                    (folder / rp).parent.mkdir(parents=True, exist_ok=True)
                    (folder / rp).write_bytes(b"x" * 10)
        (folder / "manifest.json").write_text(json.dumps(manifest))
        return folder

    def follow(self, chosen):
        (self.config / "web").mkdir(parents=True, exist_ok=True)
        (self.config / "web" / "webui.json").write_text(json.dumps({"follow": chosen}))

    def board(self, path="/", **params):
        r = self.client.get(path, params=params, headers=BOARD)
        self.assertEqual(r.status_code, 200)
        return r.text

    def tile(self, html, name):
        for t in re.findall(r'<article class="tile">.*?</article>', html, re.S):
            if f'<h3 class="tile-name">{name}</h3>' in t:
                return t
        self.fail(f"no tile for {name}")

    def checked(self):
        """Load the page once (starts the checks), wait for them, then give the board."""
        self.board()
        self.wait()
        return self.board()


class DashboardTest(CollectionCase):
    # -- what you follow --
    def test_follows_what_is_on_disk(self):
        self.have("pcsx2", stable={"Windows/pcsx2-v1.0.7z": "v1.0"})
        self.have("duckstation", nightly={"Windows/nightly/duck.zip": "latest"})
        self.start()
        followed = self.app.state.backend.followed()
        self.assertEqual(followed, {"emulator:pcsx2": "stable", "emulator:duckstation": "nightly"})
        html = self.checked()
        self.assertIn("PCSX2", html)
        self.assertIn("DuckStation", html)
        self.assertNotIn("Dolphin", html)
        self.assertIn(">NIGHTLY<", self.tile(html, "DuckStation"))

    def test_both_channels_on_disk(self):
        self.have("dolphin", stable={"Windows/a.7z": "2506"}, nightly={"Windows/nightly/b.7z": "2512-1"})
        self.start()
        self.assertEqual(self.app.state.backend.followed(), {"emulator:dolphin": "both"})
        self.assertIn("STABLE + NIGHTLY", self.tile(self.checked(), "Dolphin"))
        self.assertIn(("Dolphin", True), self.fetch.calls)
        self.assertIn(("Dolphin", False), self.fetch.calls)

    def test_webui_json_wins(self):
        self.have("pcsx2", stable={"Windows/p.7z": "v1.0"})
        self.follow({"emulator:dolphin": "nightly", "emulator:nonsense": "stable",
                     "emulator:pcsx2": "weekly"})
        self.start()
        self.assertEqual(self.app.state.backend.followed(),
                         {"emulator:dolphin": "nightly", "emulator:nonsense": "stable"})
        html = self.checked()
        self.assertIn("Dolphin", html)
        self.assertNotIn("PCSX2", html)          # on disk, but not chosen

    def test_damaged_webui_json(self):
        self.have("pcsx2", stable={"Windows/p.7z": "v1.0"})
        (self.config / "web").mkdir(parents=True)
        (self.config / "web" / "webui.json").write_text("{not json")
        self.start()
        self.assertEqual(self.app.state.backend.followed(), {"emulator:pcsx2": "stable"})

    def test_welcome_when_nothing_followed(self):
        self.start()
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Welcome to Emu Tracker", r.text)
        self.assertIn('href="/follow"', r.text)
        self.assertEqual(self.fetch.calls, [])

    def test_kind_with_nothing_followed(self):
        self.have("pcsx2", stable={"Windows/p.7z": "v1.0"})
        self.start()
        html = self.board("/tools")
        self.assertIn("You don't follow any tools yet", html)
        self.assertNotIn("Welcome", html)

    def test_launchers_and_tools_tabs(self):
        launcher = next(iter(T.LAUNCHERS))
        tool = next(iter(T.TOOLS))
        self.have(launcher, "launcher", stable={"Windows/l.zip": "1.0"})
        self.have(tool, "tool", stable={"Windows/t.zip": "1.0"})
        self.start()
        self.board("/launchers")
        self.board("/tools")
        self.wait()
        self.assertIn(T.LAUNCHERS[launcher]["name"], self.board("/launchers"))
        self.assertIn(T.TOOLS[tool]["name"], self.board("/tools"))
        self.assertNotIn(T.TOOLS[tool]["name"], self.board("/launchers"))

    # -- tiles --
    def test_update_waiting(self):
        self.have("pcsx2", stable={"Windows/pcsx2-v1.0-windows-x64.7z": "v1.0"})
        self.start()
        t = self.tile(self.checked(), "PCSX2")
        self.assertIn("On disk <strong>v1.0</strong>", t)
        self.assertIn('Latest <strong title="v2.0">v2.0</strong>', t)
        self.assertNotIn('class="tag', t)        # no tag while an update waits
        self.assertIn('action="/download/emulator/pcsx2"', t)
        self.assertRegex(t, r'class="btn btn-update" title="Download the newer[^>]*>Update<')

    def test_up_to_date(self):
        self.have("pcsx2", stable={"Windows/app-v2.0-windows-x64.7z": "v2.0"})
        self.start()
        t = self.tile(self.checked(), "PCSX2")
        self.assertIn(">Up to date<", t)
        self.assertIn('class="btn btn-off"', t)

    def test_checking_then_result(self):
        self.have("pcsx2", stable={"Windows/p.7z": "v1.0"})
        self.start()
        with mock.patch.object(self.app.state.checker, "check"):   # the check hasn't run yet
            html = self.board()
        self.assertIn("Checking…", self.tile(html, "PCSX2"))
        self.assertIn('hx-trigger="every 3s, files-changed from:body"', html.split(">", 1)[0] + ">")
        self.app.state.checker.check_stale(self.app.state.backend.followed_entries())
        self.wait()
        self.board()             # may start an icon fetch, which also keeps the refresh going
        self.wait()
        html = self.board()
        self.assertNotIn("Checking…", html)
        self.assertNotIn("every 3s", html)       # nothing running: the refresh stops

    def test_failed_check_and_retry(self):
        self.have("pcsx2", stable={"Windows/p.7z": "v1.0"})
        self.fetch.answers[("PCSX2", False)] = OSError("timed out")
        self.start()
        html = self.checked()
        t = self.tile(html, "PCSX2")
        self.assertIn(">Failed<", t)
        self.assertIn("timed out", t)
        self.assertIn('action="/check/emulator/pcsx2"', t)
        self.assertIn("Failed <span id=\"count-failed\" class=\"count\">1</span>",
                      self.client.get("/").text)
        # Retry: checks again at once (no waiting for the six hours)
        self.fetch.answers.pop(("PCSX2", False))
        r = self.client.post("/check/emulator/pcsx2", data={"q": "", "filter": "all"},
                             headers={**ORIGIN, **BOARD})
        self.assertEqual(r.status_code, 200)
        self.wait()
        self.assertNotIn(">Failed<", self.tile(self.board(), "PCSX2"))

    def test_a_failed_check_keeps_the_update_found_before(self):
        self.have("pcsx2", stable={"Windows/app-v1.0-windows-x64.7z": "v1.0"})
        self.have("dolphin", stable={"Windows/app-v2.0-windows-x64.7z": "v2.0"})
        self.start()
        self.checked()
        self.fetch.answers.update({("PCSX2", False): OSError("timed out"), ("Dolphin", False): OSError("timed out")})
        for key in ("pcsx2", "dolphin"):
            self.client.post(f"/check/emulator/{key}", headers={**ORIGIN, **BOARD})
        self.wait()
        html = self.board()
        t = self.tile(html, "PCSX2")
        self.assertRegex(t, r'class="btn btn-update"[^>]*>Update<')
        self.assertIn("the last check failed: timed out", t)
        self.assertIn(">Failed<", self.tile(html, "Dolphin"))        # no update known: the problem shows
        self.assertIn("Couldn&#39;t check", self.client.get("/follow").text)

    def test_retry_needs_origin_and_a_real_entry(self):
        self.start()
        self.assertEqual(self.client.post("/check/emulator/pcsx2").status_code, 403)
        self.assertEqual(self.client.post("/check/emulator/nope", headers=ORIGIN).status_code, 404)
        self.assertEqual(self.client.post("/check/rom/pcsx2", headers=ORIGIN).status_code, 404)

    def test_quiet_and_archived(self):
        self.have("pcsx2", stable={"Windows/app-v2.0-windows-x64.7z": "v2.0"})
        self.have("dolphin", stable={"Windows/app-v2.0-windows-x64.7z": "v2.0"})
        old = time_string(time.time() - 3 * 365 * DAY - 10 * DAY)    # (days_since uses the real date)
        self.fetch.answers[("PCSX2", False)] = release(date=old)
        self.start()
        with mock.patch.object(T, "project_archived", side_effect=lambda cfg: cfg["name"] == "Dolphin"):
            html = self.checked()
        self.assertIn(">QUIET 3Y+<", self.tile(html, "PCSX2"))
        self.assertIn(">ARCHIVED<", self.tile(html, "Dolphin"))
        quiet = self.board(filter="quiet")
        self.assertIn("PCSX2", quiet)
        self.assertIn("Dolphin", quiet)

    def test_not_downloaded_yet(self):
        self.follow({"emulator:pcsx2": "stable"})
        self.start()
        t = self.tile(self.checked(), "PCSX2")
        self.assertIn("On disk <strong>None</strong>", t)
        self.assertRegex(t, r">Download<")

    def test_retired_entry(self):
        self.have("pcsx2", stable={"Windows/p.7z": "v1.0"})
        self.start()
        with mock.patch.dict(T.EMULATORS["pcsx2"], {"retired": "taken down"}):
            t = self.tile(self.checked(), "PCSX2")
        self.assertIn(">Retired<", t)
        self.assertIn("taken down", t)
        self.assertNotIn(("PCSX2", False), self.fetch.calls)

    def test_results_kept_over_a_restart(self):
        self.have("pcsx2", stable={"Windows/p.7z": "v1.0"})
        self.start()
        self.checked()
        calls = len(self.fetch.calls)
        self.start()                             # a new server on the same /config
        self.assertIn("v2.0", self.tile(self.board(), "PCSX2"))
        self.wait()
        self.assertEqual(len(self.fetch.calls), calls)   # not checked again yet
        self.clock.now += RECHECK_AFTER + 1
        self.board()
        self.wait()
        self.assertEqual(len(self.fetch.calls), calls + 1)

    def test_custom_entry(self):
        (self.data / "emulators").mkdir(parents=True)
        (self.data / "emulators" / "custom_emulators.json").write_text(json.dumps({
            "custom_mine": {"name": "My Emu", "source": "static", "systems": ["Test"],
                            "urls": [{"url": "https://example.org/my-emu.zip", "os": "Windows"}]}}))
        self.addCleanup(T.EMULATORS.pop, "custom_mine", None)
        self.follow({"emulator:custom_mine": "stable"})
        self.start()
        t = self.tile(self.checked(), "My Emu")
        self.assertIn(">CUSTOM<", t)

    # -- search and filters --
    def test_search_words(self):
        """Each word typed starts a word of the entry; numbers are whole numbers (found by the
        maintainer: "playstation 2" showed ares, BizHawk and Provenance - PlayStation 1 and an
        Atari 2600 - besides PCSX2)."""
        emulators = [Entry("emulator", k, c) for k, c in T.table_for("emulator").items()]

        def found(q):
            return {e.key for e in emulators if dashboard.matches(e, q)}
        self.assertEqual(found("playstation 2"), {"pcsx2"})
        self.assertEqual(found("PlayStation  2"), {"pcsx2"})          # case and spaces don't matter
        self.assertIn("ares", found("playstation"))
        self.assertIn("stella", found("atari 2600"))
        self.assertNotIn("stella", found("atari 26"))                  # a number is a whole number
        self.assertEqual(found("dolphin wii"), {"dolphin"})            # name and system together
        self.assertIn("duckstation", found("duck"))
        self.assertNotIn("duckstation", found("station"))              # words are matched from the start
        self.assertEqual(found(""), {e.key for e in emulators})
        # the list's system codes, typed in full, and a few nicknames
        self.assertEqual(found("ps2"), {"pcsx2"})
        self.assertEqual(found("psx"), found("ps1"))
        self.assertIn("duckstation", found("ps1"))
        self.assertIn("project64", found("n64"))
        self.assertIn("dolphin", found("gc"))                         # GameCube (others emulate it too)
        self.assertNotIn("pcsx2", found("gc"))
        self.assertNotIn("hades", found("gb"))                         # a code isn't a prefix: gb isn't gba
        self.assertIn("hades", found("gba"))
        self.assertEqual(found("ps2 pcsx"), {"pcsx2"})

    def test_search_and_filters(self):
        self.have("pcsx2", stable={"Windows/old.7z": "v1.0"})                   # update waiting
        self.have("dolphin", stable={"Windows/app-v2.0-windows-x64.7z": "v2.0"})  # up to date
        self.start()
        self.checked()
        self.assertIn("PCSX2", self.board(q="playstation"))
        self.assertNotIn("Dolphin", self.board(q="playstation"))
        self.assertIn("Dolphin", self.board(q="DOLPHIN"))
        html = self.board(filter="updates")
        self.assertIn("PCSX2", html)
        self.assertNotIn("Dolphin", html)
        self.assertIn('id="count-updates" class="count" hx-swap-oob="true">1</span>', html)
        self.assertIn('Nothing here matches "zzz"', self.board(q="zzz"))
        html = self.board(q='<b onclick="x">')               # what you type comes back as text
        self.assertNotIn("<b onclick", html)
        self.assertIn("&lt;b onclick=", html)
        self.assertNotIn("<b onclick", self.client.get("/", params={"q": '<b onclick="x">'}).text)
        self.assertIn("Dolphin", self.board(filter="bogus"))      # unknown filter = All

    def test_page_or_board(self):
        self.have("pcsx2", stable={"Windows/p.7z": "v1.0"})
        self.start()
        page = self.client.get("/?q=pcsx2").text
        self.assertIn("<html", page)
        self.assertIn('value="pcsx2"', page)                       # the search box keeps it
        board = self.board(q="pcsx2")
        self.assertNotIn("<html", board)
        self.assertTrue(board.startswith('<div id="board"'))
        # htmx's history restore wants the whole page
        r = self.client.get("/", headers={**BOARD, "HX-History-Restore-Request": "true"})
        self.assertIn("<html", r.text)

    # -- Check now --
    def test_check_now(self):
        self.have("pcsx2", stable={"Windows/p.7z": "v1.0"})
        self.have(next(iter(T.TOOLS)), "tool", stable={"Windows/t.zip": "1.0"})
        self.start()
        self.checked()
        calls = len(self.fetch.calls)
        r = self.client.post("/check", data={"kind": "emulator", "q": "", "filter": "updates"},
                             headers=ORIGIN)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "/?filter=updates")
        self.wait()
        self.assertEqual(len(self.fetch.calls), calls + 2)        # every kind, now
        r = self.client.post("/check", data={"kind": "tool"}, headers={**ORIGIN, **BOARD})
        self.assertTrue(r.text.startswith('<div id="board"'))
        self.assertEqual(self.client.post("/check").status_code, 403)   # origin check
        self.wait()

    def test_status_strip(self):
        self.have("pcsx2", stable={"Windows/p.7z": "v1.0"})
        self.start()
        self.checked()
        self.app.state.backend.measure_now()
        html = self.board()
        self.assertIn("1 followed", html)
        self.assertIn("Last checked", html)
        self.assertIn("in the collection (0.0 B older versions)", html)

    # -- release notes --
    def test_notes(self):
        self.have("pcsx2", stable={"Windows/p.7z": "v1.0"})
        self.fetch.answers[("PCSX2", False)] = release(
            notes_text="Read this first\n\n## What's Changed\n* Faster", url="https://github.com/PCSX2/pcsx2/releases/tag/v2.0")
        self.start()
        self.checked()
        r = self.client.get("/notes/emulator/pcsx2", headers={"HX-Request": "true"})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("<html", r.text)
        self.assertIn("PCSX2 v2.0 · released 2033-05-01", r.text)
        self.assertIn('href="https://github.com/PCSX2/pcsx2"', r.text)            # project
        self.assertIn('href="https://github.com/PCSX2/pcsx2/releases/tag/v2.0"', r.text)
        self.assertIn("<h2>What&#x27;s Changed</h2>", r.text.replace("What's", "What&#x27;s"))
        self.assertIn('<form method="dialog">', r.text)
        page = self.client.get("/notes/emulator/pcsx2")                         # without htmx
        self.assertIn("<html", page.text)
        self.assertNotIn('method="dialog"', page.text)
        self.assertEqual(self.client.get("/notes/emulator/nope").status_code, 404)

    def test_notes_both_channels(self):
        self.have("dolphin", stable={"Windows/a.7z": "1"}, nightly={"Windows/nightly/b.7z": "2"})
        self.fetch.answers[("Dolphin", True)] = release("2512-100", notes_text="dev notes")
        self.start()
        self.checked()
        r = self.client.get("/notes/emulator/dolphin", headers={"HX-Request": "true"}).text
        self.assertIn('data-notes-tab="0"', r)
        self.assertIn(">Nightly</button>", r)
        self.assertIn("dev notes", r)

    def test_notes_safe(self):
        html = str(notes.render(
            "<script>alert(1)</script> <img src=x onerror=alert(2)>\n"
            "[bad](javascript:alert(3)) [good](https://example.org) ![badge](https://img.example/b.svg)\n"
            "<a href=\"https://ok.example\"><b>ok</b></a> <iframe src=https://evil></iframe>\n"
            "```\n<b>code stays text</b>\n```"))
        self.assertNotIn("<script", html)
        self.assertNotIn("onerror", html)
        self.assertNotIn("<iframe", html)
        self.assertNotIn('href="javascript', html)
        self.assertNotIn("<img", html)
        self.assertIn("badge", html)                                  # the picture's text
        self.assertIn('<a href="https://example.org" target="_blank" rel="noopener noreferrer nofollow">good</a>', html)
        self.assertIn('href="https://ok.example"', html)              # HTML links kept as links
        self.assertIn("&lt;b&gt;code stays text&lt;/b&gt;", html)

    def test_notes_line_breaks(self):
        self.assertIn("one<br />\ntwo", str(notes.render("one\ntwo")))

    # -- icons --
    def test_icon_cached_and_served(self):
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
        self.have("duckstation", nightly={"Windows/nightly/d.zip": "latest"})
        self.start()
        with mock.patch.object(icons_mod, "_get", return_value=png) as get:
            self.board()
            self.wait()
            t = self.tile(self.board(), "DuckStation")
        self.assertIn('<img class="tile-icon" src="/icons/emulator/duckstation"', t)
        self.assertTrue(get.called)
        r = self.client.get("/icons/emulator/duckstation")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-type"], "image/png")
        self.assertEqual(r.content, png)
        self.assertIn("sandbox", r.headers["content-security-policy"])
        self.assertEqual(self.client.get("/icons/emulator/pcsx2").status_code, 404)

    def test_icon_not_a_picture(self):
        self.have("duckstation", nightly={"Windows/nightly/d.zip": "latest"})
        self.start()
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        with mock.patch.object(icons_mod, "_get", return_value=svg):
            self.board()
            self.wait()
            t = self.tile(self.board(), "DuckStation")
        self.assertIn('class="tile-letter', t)                        # the letter tile
        self.assertEqual(self.client.get("/icons/emulator/duckstation").status_code, 404)

    def test_icon_network_problem_not_retried_at_once(self):
        self.have("duckstation", nightly={"Windows/nightly/d.zip": "latest"})
        self.start()
        with mock.patch.object(icons_mod, "_get", side_effect=OSError("offline")) as get:
            self.board()
            self.wait()
            tries = get.call_count
            self.board()
            self.wait()
            self.assertEqual(get.call_count, tries)
            self.clock.now += 3601
            self.board()
            self.wait()
            self.assertGreater(get.call_count, tries)

    def test_no_icon_entry(self):
        self.have("pcsx2", stable={"Windows/p.7z": "v1.0"})
        self.start()
        with mock.patch.dict(T.EMULATORS["pcsx2"], {"icon": ""}), \
                mock.patch.object(icons_mod, "_get") as get:
            self.tile(self.checked(), "PCSX2")
        get.assert_not_called()

    # -- read-only --
    def test_never_writes_to_the_collection(self):
        self.have("pcsx2", stable={"Windows/p.7z": "v1.0"})
        self.have("dolphin", stable={"Windows/a.7z": "1"}, nightly={"Windows/nightly/b.7z": "2"})
        before = snapshot(self.data)
        self.start()
        self.checked()
        self.client.post("/check", data={"kind": "emulator"}, headers=ORIGIN)
        self.client.post("/check/emulator/pcsx2", headers=ORIGIN)
        self.client.get("/notes/emulator/dolphin")
        self.wait()
        self.app.state.backend.measure_now()
        self.assertEqual(snapshot(self.data), before)

    def test_signed_out(self):
        self.start()
        self.client.post("/signout", headers=ORIGIN)
        for path in ("/", "/tools", "/notes/emulator/pcsx2", "/icons/emulator/pcsx2"):
            self.assertEqual(self.client.get(path).status_code, 303, path)


def time_string(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def snapshot(folder):
    out = {}
    for dp, _dirs, files in os.walk(folder):
        for f in files:
            p = os.path.join(dp, f)
            st = os.stat(p)
            out[p] = (st.st_size, st.st_mtime_ns)
    return out


if __name__ == "__main__":
    unittest.main()
