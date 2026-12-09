# SPDX-License-Identifier: GPL-3.0-or-later
"""Problem banners (build step 7): the collection folder, the volume, a busy collection and
GitHub's hourly limit."""

import _env  # noqa: F401  (first: paths and throwaway folders)

import os
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from test_dashboard import ORIGIN, CollectionCase

from emutracker import tracker as T
from emutracker_web import prefs, problems
from emutracker_web.releases import ReleaseStore

NOW = 2_000_000_000.0


class BannersTest(unittest.TestCase):
    def setUp(self):
        self.data = _env.temp_dir() / "data"
        self.data.mkdir()
        self.settings = SimpleNamespace(data_dir=self.data)
        self.downloads = SimpleNamespace(busy_since=None)
        self.store = ReleaseStore(_env.temp_dir() / "releases.json", clock=lambda: NOW)
        self.addCleanup(lambda: T.GITHUB.update(token="", source=""))

    def kinds(self, **kw):
        kw.setdefault("container", False)
        return [b.kind for b in problems.current(self.settings, self.downloads, self.store, NOW, **kw)]

    def test_none(self):
        self.assertEqual(self.kinds(), [])

    def test_folder_missing(self):
        self.settings.data_dir = self.data / "gone"
        banners = problems.current(self.settings, self.downloads, self.store, NOW, container=False)
        self.assertEqual([b.kind for b in banners], ["folder"])
        self.assertEqual(banners[0].title, "Collection folder not found")

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can write anywhere")
    def test_folder_read_only(self):
        self.data.chmod(0o555)
        self.addCleanup(self.data.chmod, 0o755)
        banners = problems.current(self.settings, self.downloads, self.store, NOW, container=False)
        self.assertEqual(banners[0].title, "Can't save to the collection folder")

    def test_not_a_volume(self):
        mounted = f"1 1 0:52 /data/software/emulation {self.data} rw - fuse.shfs shfs rw\n"
        self.assertEqual(self.kinds(container=True, mountinfo=mounted), [])
        self.assertEqual(self.kinds(container=True, mountinfo="1 1 0:1 / / rw - overlay overlay rw\n"),
                         ["volume"])
        self.assertEqual(self.kinds(container=False, mountinfo=""), [])     # outside a container: fine

    def test_busy(self):
        self.downloads.busy_since = NOW - 5
        self.assertEqual(self.kinds(), ["busy"])

    def test_busy_while_another_program_holds_the_lock(self):
        root = T.emulators_folder(self.data)
        root.mkdir()
        lock = root / T.LOCK_FILE
        holder = subprocess.Popen(
            [sys.executable, "-c", "import fcntl, sys, time\n"
             "f = open(sys.argv[1], 'a+'); fcntl.flock(f, fcntl.LOCK_EX); print('held', flush=True)\n"
             "sys.stdin.read()", str(lock)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.stdin.close)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        self.assertEqual(self.kinds(), ["busy"])
        holder.stdin.close()
        holder.wait(10)
        self.assertEqual(self.kinds(), [])
        with T.COLLECTION_LOCK.hold(root):            # this program's own lock isn't "another copy"
            self.assertEqual(self.kinds(), [])

    def test_hourly_limit(self):
        self.store.put("emulator:pcsx2", False, None, f"{T.RATE_LIMITED} - GitHub's limit of 60 checks")
        banners = problems.current(self.settings, self.downloads, self.store, NOW, container=False)
        self.assertEqual([b.kind for b in banners], ["limit"])
        self.assertEqual(banners[0].href, "/settings#token")           # no token: add one
        T.GITHUB.update(token="ghp_x", source="test")
        banners = problems.current(self.settings, self.downloads, self.store, NOW, container=False)
        self.assertEqual(banners[0].href, "")
        # an hour later it's over
        self.assertEqual([b.kind for b in problems.current(
            self.settings, self.downloads, self.store, NOW + 3601, container=False)], [])

    def test_keys_change_with_the_problem(self):
        self.downloads.busy_since = NOW
        first = problems.current(self.settings, self.downloads, self.store, NOW, container=False)[0].key
        self.downloads.busy_since = NOW + 600
        second = problems.current(self.settings, self.downloads, self.store, NOW, container=False)[0].key
        self.assertNotEqual(first, second)

    def test_mount_points(self):
        info = "1 1 0:52 /appdata/x /config rw - fuse.shfs shfs rw\n2 1 0:1 /a\\040b /my\\040data rw - ext4 sda rw\n"
        self.assertEqual(prefs.mount_points(info), {"/config", "/my data"})


class DashboardBannersTest(CollectionCase):
    def test_shown_on_the_dashboard(self):
        self.have("pcsx2", stable={"Windows/a.7z": "v1.0"})
        self.start()
        self.app.state.downloads.busy_since = 1.0
        page = self.client.get("/").text
        self.assertIn('class="banner banner-amber"', page)
        self.assertIn('data-banner="busy:1"', page)
        self.assertIn('id="banners" class="banners"', page)
        # and redrawn with the board (htmx), out of band
        board = self.client.get("/", headers={"HX-Request": "true", "HX-Target": "board"}).text
        self.assertIn('id="banners" class="banners" hx-swap-oob="true"', board)

    def test_phone_navigation(self):
        self.have("pcsx2", stable={"Windows/a.7z": "v1.0"})
        self.start()
        page = self.client.get("/launchers").text
        nav = page[page.index('<nav class="bottombar"'):]
        self.assertIn('<a href="/launchers" aria-current="page">', nav)          # Library = this tab
        self.assertIn('<a href="/downloads">', nav)
        self.assertIn('<nav class="kind-switch"', page)
        self.assertIn('<a href="/launchers" aria-current="page">Launchers</a>', page)
        settings = self.client.get("/settings").text
        nav = settings[settings.index('<nav class="bottombar"'):]
        self.assertIn('<a href="/">', nav)
        self.assertIn('<a href="/settings" aria-current="page">', nav)
        # Downloads on a page of its own, with live updates
        downloads = self.client.get("/downloads").text
        self.assertIn('class="side panel side-page"', downloads)
        self.assertIn("data-live", downloads)
        self.assertIn(">Queue<", downloads)
        self.assertIn('<a href="/downloads" aria-current="page">', downloads)

    def test_first_start(self):
        self.start()
        page = self.client.get("/").text
        self.assertIn("Welcome to Emu Tracker", page)
        self.assertIn("Tip: add a GitHub token", page)
        self.assertRegex(page, r'<button type="button" class="btn btn-check" disabled')
        with mock.patch.dict(T.GITHUB, token="ghp_x"):
            self.assertNotIn("Tip: add a GitHub token", self.client.get("/").text)


if __name__ == "__main__":
    unittest.main()
