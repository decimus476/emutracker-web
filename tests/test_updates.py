# SPDX-License-Identifier: GPL-3.0-or-later
"""New versions of the web UI: the daily check of its GitHub releases (updates.Updates), the top
bar's "New version" link, the Release notes page, and the notes in CHANGELOG.md."""

import _env  # noqa: F401  (first: paths and throwaway folders)

import importlib.util
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from emutracker import tracker as T
from emutracker_web import __version__, updates
from emutracker_web.app import create_app
from emutracker_web.settings import Settings

ORIGIN = {"Origin": "http://testserver"}
ROOT = Path(__file__).resolve().parent.parent


def gh(version, body="", **extra):
    """A release as GitHub's /releases list gives it."""
    return {"tag_name": f"v{version}", "html_url": f"https://github.com/o/r/releases/tag/v{version}",
            "body": body, "published_at": "2026-12-20T10:00:00Z", "draft": False, "prerelease": False, **extra}


NEWER = "99.0.0"
RELEASES = [gh(NEWER, "- Something **new**"), gh("98.0.0", "- Draft", draft=True),
            gh(__version__, "- What this one brought")]


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class Check(unittest.TestCase):
    def test_daily_and_told_once(self):
        clock, told = Clock(), []
        u = updates.Updates(clock, report=told.append)
        with mock.patch.object(T, "get_json", return_value=RELEASES) as get:
            u.check()
            u.check()                                    # the same day: not fetched again
            self.assertEqual(get.call_count, 1)
            self.assertIn("/repos/decimus476/emutracker-web/releases", get.call_args.args[0])
            clock.now += updates.CHECK_EVERY
            u.check()
            self.assertEqual(get.call_count, 2)
        self.assertEqual(u.latest(), NEWER)
        self.assertEqual([r["version"] for r in u.newer()], [NEWER])          # not the draft
        self.assertEqual(u.mine()["notes"], "- What this one brought")
        self.assertEqual(len(told), 1)                                       # one activity line
        self.assertIn(f"Emu Tracker web {NEWER} is available", told[0])

    def test_a_failed_check_keeps_what_was_known(self):
        clock = Clock()
        u = updates.Updates(clock)
        with mock.patch.object(T, "get_json", return_value=RELEASES):
            u.check()
        clock.now += updates.CHECK_EVERY
        with mock.patch.object(T, "get_json", side_effect=OSError("offline")):
            u.check()                                    # never raises
        self.assertEqual(u.latest(), NEWER)
        self.assertEqual(u.error, "offline")

    def test_nothing_newer(self):
        u = updates.Updates(Clock())
        with mock.patch.object(T, "get_json", return_value=[gh(__version__), gh("0.0.1")]):
            u.check()
        self.assertEqual(u.latest(), "")


class Pages(unittest.TestCase):
    def setUp(self):
        folder = _env.temp_dir()
        settings = Settings(user="admin", password="secret", data_dir=folder / "data",
                            config_dir=folder / "config", auth=True)
        self.app = create_app(settings)
        self.client = TestClient(self.app, base_url="http://testserver", follow_redirects=False)
        self.client.post("/signin", data={"username": "admin", "password": "secret"}, headers=ORIGIN)

    def test_new_version_in_the_top_bar_and_its_notes(self):
        self.assertNotIn("New version", self.client.get("/settings").text)
        with mock.patch.object(T, "get_json", return_value=RELEASES):
            self.app.state.updates.check()
        settings = self.client.get("/settings").text
        self.assertIn(f"New version</span><span>{NEWER}</span>", settings)      # the top bar
        self.assertIn('href="/release-notes"', settings)
        page = self.client.get("/release-notes").text
        self.assertIn(f"Updating to {NEWER}", page)
        self.assertIn("Check for Updates", page)                               # how, on Unraid
        self.assertIn("Something <strong>new</strong>", page)                   # Markdown, safely
        self.assertIn("What this one brought", page)                            # your version's
        self.assertNotIn("Draft", page)

    def test_up_to_date(self):
        with mock.patch.object(T, "get_json", return_value=[gh(__version__, "- Mine")]):
            self.app.state.updates.check()
        page = self.client.get("/release-notes").text
        self.assertNotIn("Updating to", page)
        self.assertNotIn("New version", page)
        self.assertIn("Mine", page)

    def test_offline(self):
        answer = threading.Event()

        def offline(_url):
            answer.wait(5)
            raise OSError("no network")
        with mock.patch.object(T, "get_json", side_effect=offline) as get:
            page = self.client.get("/release-notes").text          # not fetched yet: tried once now
            self.assertIn("Getting the release notes", page)        # in the background
            self.assertIn('hx-get="/release-notes"', page)          # the page asks again shortly
            answer.set()
            for _ in range(500):
                if not self.app.state.updates.checking:
                    break
                time.sleep(0.01)
            page = self.client.get("/release-notes", headers={"HX-Request": "true"}).text
        self.assertEqual(get.call_count, 1)                         # asking again checks nothing
        self.assertNotIn("hx-get=\"/release-notes\"", page)
        self.assertIn("Couldn't get the release notes from GitHub (no network)", page)
        self.assertIn("https://github.com/decimus476/emutracker-web/releases", page)


class Changelog(unittest.TestCase):
    def test_this_version_has_notes(self):
        """The release workflow publishes this version's notes; until the release, new work
        goes under "Unreleased"."""
        spec = importlib.util.spec_from_file_location("changelog", ROOT / "scripts" / "changelog.py")
        changelog = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(changelog)
        text = changelog.FILE.read_text(encoding="utf-8")
        self.assertTrue(changelog.notes(text, __version__) or changelog.sections(text).get("Unreleased"))
        self.assertIn("0.2.0", changelog.sections(text))


if __name__ == "__main__":
    unittest.main()
