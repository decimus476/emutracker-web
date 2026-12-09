# SPDX-License-Identifier: GPL-3.0-or-later
"""The Settings page (build step 6): schedule and theme saved in webui.json; the
GitHub token (write-only); Trim now; Sign out on all devices; when the schedule runs."""

import _env  # noqa: F401  (first: paths and throwaway folders)

import datetime as dt
import json
import os
import re
import time
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from emutracker import tracker as T
from emutracker_web import icons as icons_mod
from emutracker_web import prefs
from emutracker_web import schedule as schedule_mod
from emutracker_web.app import create_app
from emutracker_web.settings import Settings

ORIGIN = {"Origin": "http://testserver"}
HX = {"HX-Request": "true", **ORIGIN}
TOKEN = "github_pat_" + "A1b2" * 10


class Clock:
    def __init__(self, when):
        self.now = when

    def __call__(self):
        return self.now


def at(text, tz="Europe/London"):
    """A timestamp from "2026-12-08 04:00" in a time zone."""
    return dt.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(tz)).timestamp()


class SettingsTest(unittest.TestCase):
    def setUp(self):
        folder = _env.temp_dir()
        self.data, self.config = folder / "data", folder / "config"
        patches = [mock.patch.object(T, "fetch_release", side_effect=OSError("offline in tests")),
                   mock.patch.object(T, "project_archived", return_value=False),
                   mock.patch.object(T, "check_github_token", return_value=(True, "GitHub accepted it")),
                   mock.patch.object(icons_mod, "_get", side_effect=OSError("offline in tests")),
                   mock.patch.dict(os.environ, {"TZ": "Europe/London"})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop(T.TOKEN_ENV, None)
        self.clock = Clock(at("2026-12-08 10:00"))
        self.make_app(auth=True)
        self.addCleanup(lambda: (T.save_github_token(""), T.load_github_token()))

    def make_app(self, auth=True):
        settings = Settings(user="admin", password="secret", data_dir=self.data, config_dir=self.config,
                            auth=auth)
        self.app = create_app(settings, clock=self.clock)
        self.client = TestClient(self.app, base_url="http://testserver", follow_redirects=False)
        if auth:
            self.client.post("/signin", data={"username": "admin", "password": "secret"}, headers=ORIGIN)
        self.webui = self.config / "web" / "webui.json"

    def form(self, **changes):
        data = {"time": "04:00", "theme": "auto"}
        data.update(changes)
        return data

    # -- the page and Save --
    def test_page(self):
        page = self.client.get("/settings").text
        self.assertRegex(page, r'href="/settings"[^>]*aria-current="page"')
        for heading in ("Schedule", "Disk space", "GitHub token", "Folders", "Appearance", "Account", "About"):
            self.assertIn(f">{heading}</h2>", page)
        self.assertIn("Time zone: Europe/London (the container's TZ setting)", page)
        self.assertIn("The schedule is off.", page)               # off until switched on
        self.assertNotIn('name="schedule_on" form="settings-form" checked', page)
        self.assertIn(T.app_version(), page)

    def test_save(self):
        r = self.client.post("/settings", data=self.form(schedule_on="on", time="03:30", schedule_trim="on",
                                                          theme="dark"),
                             headers=ORIGIN)
        self.assertEqual(r.status_code, 303)
        self.assertIn('et_theme=""', r.headers["set-cookie"])     # this browser's own choice goes
        saved = json.loads(self.webui.read_text())
        self.assertEqual(saved["schedule"], {"on": True, "time": "03:30", "trim": True})
        self.assertEqual(saved["theme"], "dark")
        self.assertIn('<div class="savebar" data-savebar>', self.client.get("/settings").text)   # hidden until a change
        page = self.client.get("/settings?saved=settings").text
        self.assertIn('<div class="savebar" data-savebar data-just-saved>', page)
        self.assertIn('class="theme-dark"', page)
        self.assertIn("Next run: tomorrow at 03:30.", page)
        self.assertIn("Saved.", page)
        self.assertIn("Schedule: every day at 03:30, then trim old versions", "\n".join(self.app.state.activity.last()))
        # the moon / sun button's cookie still wins in its own browser
        self.client.cookies.set("et_theme", "light")
        self.assertIn('class="theme-light"', self.client.get("/settings").text)

    def test_save_keeps_other_settings(self):
        self.app.state.backend.save_webui(follow={"emulator:pcsx2": "stable"}, keep_old=2)
        self.client.post("/settings", data=self.form(), headers=ORIGIN)
        saved = json.loads(self.webui.read_text())
        self.assertEqual(saved["follow"], {"emulator:pcsx2": "stable"})
        self.assertEqual(saved["keep_old"], 2)

    def test_problems_shown_and_nothing_saved(self):
        r = self.client.post("/settings", data=self.form(time="25:99"), headers=ORIGIN)
        self.assertEqual(r.status_code, 400)
        self.assertIn("The time of the daily run", r.text)
        self.assertFalse(self.webui.exists())

    def test_needs_origin(self):
        self.assertEqual(self.client.post("/settings", data=self.form()).status_code, 403)
        self.assertEqual(self.client.post("/settings/token", data={"token": TOKEN}).status_code, 403)
        self.assertEqual(self.client.post("/signout-all").status_code, 403)

    # -- the token --
    def test_token_saved_checked_and_never_shown(self):
        r = self.client.post("/settings/token", data={"token": TOKEN}, headers=ORIGIN)
        self.assertEqual(r.status_code, 303)
        self.assertIn(TOKEN, T.token_file().read_text())           # Emu Tracker's own file
        self.assertEqual(T.GITHUB["token"], TOKEN)
        self.app.state.token.wait()
        page = self.client.get("/settings").text
        self.assertIn("✓ Token saved", page)
        self.assertIn("GitHub accepted it", page)
        self.assertNotIn(TOKEN, page)
        self.assertNotIn(TOKEN, "\n".join(self.app.state.activity.last()))
        self.client.post("/settings/token/remove", headers=ORIGIN)
        self.assertEqual(T.GITHUB["token"], "")
        self.assertNotIn(TOKEN, T.token_file().read_text())
        self.assertNotIn("Token saved", self.client.get("/settings").text)

    def test_token_answer_shown_straight_after_saving(self):
        self.client.post("/settings/token", data={"token": TOKEN}, headers=ORIGIN)
        page = self.client.get("/settings").text                  # no waiting here
        self.assertIn("✓ Token saved", page)
        self.assertNotIn('hx-get="/settings/token-status"', page)

    def test_slow_answer_updates_itself(self):
        import threading
        go = threading.Event()

        def slow():
            go.wait(10)
            return True, "GitHub accepted it"
        with mock.patch.object(T, "check_github_token", side_effect=slow), \
                mock.patch.object(self.app.state.token, "wait"):
            self.client.post("/settings/token", data={"token": TOKEN}, headers=ORIGIN)
            page = self.client.get("/settings").text
            self.assertIn("checking it with GitHub…", page)
            self.assertIn('hx-get="/settings/token-status" hx-trigger="load delay:2s"', page)
            go.set()
            self.app.state.token.checking and time.sleep(0.2)
        self.app.state.token.wait()
        part = self.client.get("/settings/token-status", headers=HX).text
        self.assertIn("✓ Token saved", part)
        self.assertNotIn("hx-get", part)

    def test_working_token_retries_failed_checks(self):
        backend, checker = self.app.state.backend, self.app.state.checker
        entry = backend.entries("emulator")[0]
        backend.save_webui(follow={entry.id: "stable"})
        checker.store.put(entry.id, False, None, "GitHub's hourly limit reached")
        with mock.patch.object(checker, "check") as check:
            self.client.post("/settings/token", data={"token": TOKEN}, headers=ORIGIN)
        check.assert_called_once_with(mock.ANY, False)
        self.assertIn("Checking again the 1 release that couldn't be checked",
                      "\n".join(self.app.state.activity.last()))

    def test_time_zone_not_set_or_unknown(self):
        with mock.patch.dict(os.environ, {"TZ": ""}):
            self.assertIn("the container has no TZ setting, so UTC is used", self.client.get("/settings").text)
        with mock.patch.dict(os.environ, {"TZ": "New York"}):
            self.assertIn("the container's TZ setting is \"New York\", which isn't a time zone name", self.client.get("/settings").text)

    def test_token_not_working(self):
        with mock.patch.object(T, "check_github_token", return_value=(False, "GitHub rejected it")):
            self.client.post("/settings/token", data={"token": TOKEN}, headers=ORIGIN)
            self.app.state.token.wait()
        self.assertIn("✗ Token saved, but not working", self.client.get("/settings").text)

    def test_bad_token(self):
        r = self.client.post("/settings/token", data={"token": "not a token!"}, headers=ORIGIN)
        self.assertEqual(r.status_code, 400)
        self.assertIn("doesn&#39;t look like a GitHub token", r.text)
        self.assertEqual(T.GITHUB.get("token", ""), "")

    def test_token_from_the_container(self):
        with mock.patch.dict(os.environ, {T.TOKEN_ENV: TOKEN}):
            page = self.client.get("/settings").text
            self.assertIn("Set in the container's settings", page)
            self.assertNotIn('name="token"', page)
            self.assertEqual(self.client.post("/settings/token", data={"token": TOKEN}, headers=ORIGIN).status_code, 409)

    # -- Trim now --
    def old_versions(self, n):
        arch = T.emulators_folder(self.data) / "PCSX2" / "_archive"
        arch.mkdir(parents=True)
        for i in range(n):
            f = arch / f"v{i}__pcsx2.zip"
            f.write_bytes(b"x" * 100)
            os.utime(f, (1_000_000 + i, 1_000_000 + i))
        return arch

    def test_trim_now(self):
        arch = self.old_versions(4)
        self.app.state.backend.save_webui(keep_old=1)
        r = self.client.get("/ask/trim", headers=HX)
        self.assertIn("Trim old versions now?", r.text)
        self.assertIn("3 versions, 300.0 B", r.text)
        self.assertIn("Delete 3 old versions", r.text)
        r = self.client.post("/trim", headers=HX)
        self.assertEqual(r.status_code, 204)
        for _ in range(200):
            if not self.app.state.schedule.running:
                break
            time.sleep(0.01)
        self.assertEqual(sorted(p.name for p in arch.iterdir() if p.name.endswith(".zip")), ["v3__pcsx2.zip"])
        self.assertIn("Trim now: removed 3 old versions", "\n".join(self.app.state.activity.last()))
        self.assertIn("Last trimmed today at 10:00 (3 old versions, 300.0 B freed)", self.client.get("/settings").text)

    def test_nothing_to_trim(self):
        self.old_versions(2)
        self.app.state.backend.save_webui(keep_old=0)
        self.assertIn("Keep old versions on the Follow page is 0", self.client.get("/ask/trim", headers=HX).text)
        self.app.state.backend.save_webui(keep_old=3)
        self.assertIn("No project has more than 3 old versions", self.client.get("/ask/trim", headers=HX).text)

    # -- the account --
    def test_sign_out_in_account(self):
        page = self.client.get("/settings").text
        account = page[page.index('aria-labelledby="h-account"'):]
        self.assertIn('<form method="post" action="/signout"><button type="submit" class="btn btn-dark">Sign out</button></form>', account)
        self.assertIn('class="topbar-signout"', page)           # still in the top bar (hidden on phones)

    def test_sign_out_everywhere(self):
        other = TestClient(self.app, base_url="http://testserver", follow_redirects=False)
        other.post("/signin", data={"username": "admin", "password": "secret"}, headers=ORIGIN)
        self.assertEqual(other.get("/settings").status_code, 200)
        self.assertIn("Sign out on all devices?", self.client.get("/ask/signout-all", headers=HX).text)
        r = self.client.post("/signout-all", headers=HX)
        self.assertEqual(r.headers["HX-Redirect"], "/signin")
        self.assertEqual(other.get("/settings").status_code, 303)
        self.assertEqual(self.client.get("/settings").status_code, 303)

    def test_without_sign_in(self):
        self.make_app(auth=False)
        page = self.client.get("/settings").text
        self.assertIn("Signing in is switched off", page)
        self.assertNotIn("/ask/signout-all", page)


class ServerPathsTest(unittest.TestCase):
    # the maintainer's Unraid server, from /proc/self/mountinfo inside the container
    UNRAID = (
        "4811 4802 0:52 /appdata/emutracker-web /config rw,nosuid,nodev,noatime - fuse.shfs shfs rw,user_id=0\n"
        "4812 4802 0:52 /data/software/emulation /data rw,nosuid,nodev,noatime - fuse.shfs shfs rw,user_id=0\n"
        "4813 4802 0:30 / /etc/hosts rw,relatime - btrfs /dev/loop2 rw\n")

    def test_unraid_shares(self):
        self.assertEqual(prefs.server_paths(["/data", "/config"], self.UNRAID),
                         {"/data": "/mnt/user/data/software/emulation",
                          "/config": "/mnt/user/appdata/emutracker-web"})

    def test_other_setups_show_nothing(self):
        other = ("10 1 8:1 /srv/emulation /data rw - ext4 /dev/sda1 rw\n"
                 "11 1 0:52 /appdata/x /config rw - fuse.mergerfs pool rw\n")
        self.assertEqual(prefs.server_paths(["/data", "/config"], other), {})
        self.assertEqual(prefs.server_paths(["/elsewhere"], self.UNRAID), {})

    def test_spaces_in_names(self):
        line = "1 1 0:52 /data/My\\040Games /data rw - fuse.shfs shfs rw\n"
        self.assertEqual(prefs.server_paths(["/data"], line), {"/data": "/mnt/user/data/My Games"})

    def test_folders_card(self):
        folder = _env.temp_dir()
        data, config = folder / "data", folder / "config"
        info = (f"1 1 0:52 /data/software/emulation {data} rw - fuse.shfs shfs rw\n"
                f"2 1 0:52 /appdata/emutracker-web {config} rw - fuse.shfs shfs rw\n")
        real = prefs.server_paths
        with mock.patch.object(prefs, "server_paths", lambda folders: real(folders, info)), \
             mock.patch.object(T, "fetch_release", side_effect=OSError("offline in tests")):
            app = create_app(Settings(user="admin", password="secret", data_dir=data,
                                      config_dir=config, auth=False))
            page = TestClient(app, base_url="http://testserver").get("/settings").text
        self.assertIn("<code>/mnt/user/data/software/emulation</code>", page)
        self.assertIn("<code>/mnt/user/appdata/emutracker-web</code>", page)
        self.assertEqual(page.count("<dt>on the server</dt>"), 2)


class ScheduleTest(unittest.TestCase):
    """When runs are due (with a clock that's set by hand)."""

    def setUp(self):
        folder = _env.temp_dir()
        for p in [mock.patch.dict(os.environ, {"TZ": "Europe/London"}),
                  mock.patch.object(T, "fetch_release", side_effect=OSError("offline in tests")),
                  mock.patch.object(T, "project_archived", return_value=False)]:
            p.start()
            self.addCleanup(p.stop)
        self.clock = Clock(at("2026-12-08 03:00"))
        self.app = create_app(Settings(user="admin", password="x", data_dir=folder / "data",
                                       config_dir=folder / "config", auth=False), clock=self.clock)
        self.sched = self.app.state.schedule
        self.backend = self.app.state.backend

    def switch_on(self, when="04:00", trim=False):
        self.backend.save_webui(schedule={"on": True, "time": when, "trim": trim}, follow={})
        self.sched.armed()

    def test_off_by_default(self):
        self.clock.now = at("2026-12-08 04:00")
        self.assertFalse(self.sched.due())
        self.assertIsNone(self.sched.next_run())

    def test_daily_at_the_time(self):
        self.switch_on()
        self.assertEqual(self.sched.next_run(), at("2026-12-08 04:00"))
        self.assertFalse(self.sched.due())
        self.clock.now = at("2026-12-08 04:00")
        self.assertTrue(self.sched.due())
        self.sched.run_now(wait=True)
        self.assertFalse(self.sched.due())                       # once a day
        self.assertEqual(self.sched.next_run(), at("2026-12-09 04:00"))
        self.assertIn("Scheduled run: everything is up to date", "\n".join(self.app.state.activity.last()))
        self.clock.now = at("2026-12-09 04:00")
        self.assertTrue(self.sched.due())

    def test_missed_runs(self):
        self.switch_on()
        self.clock.now = at("2026-12-08 04:50")                  # the server was restarting
        self.assertTrue(self.sched.due())
        self.clock.now = at("2026-12-08 05:30")                  # too late: tomorrow
        self.assertFalse(self.sched.due())
        self.assertEqual(self.sched.next_run(), at("2026-12-09 04:00"))

    def test_switched_on_after_the_time_waits_for_tomorrow(self):
        self.clock.now = at("2026-12-08 04:30")
        self.switch_on("04:00")
        self.assertFalse(self.sched.due())
        self.assertEqual(self.sched.next_run(), at("2026-12-09 04:00"))

    def test_time_zone(self):
        self.switch_on("04:00")
        with mock.patch.dict(os.environ, {"TZ": "America/New_York"}):
            self.assertEqual(self.sched.next_run(), at("2026-12-08 04:00", "America/New_York"))
        with mock.patch.dict(os.environ, {"TZ": ""}):
            self.assertEqual(schedule_mod.zone()[1], "UTC")

    def test_online_list_daily_without_the_schedule(self):
        with mock.patch.object(T, "check_online") as online:
            self.sched.refresh_list()                  # the loop does this every tick
        online.assert_called_once_with()
        with mock.patch.object(T, "check_online", side_effect=OSError("offline")):
            self.sched.refresh_list()                  # a failure never stops the loop

    def test_run_then_trim(self):
        arch = T.emulators_folder(self.backend.settings.data_dir) / "PCSX2" / "_archive"
        arch.mkdir(parents=True)
        for i in range(3):
            (arch / f"v{i}__a.zip").write_bytes(b"x")
            os.utime(arch / f"v{i}__a.zip", (1_000_000 + i,) * 2)
        self.backend.save_webui(keep_old=1)
        self.switch_on(trim=True)
        self.sched.run_now(wait=True)
        self.assertEqual([p.name for p in arch.iterdir() if p.suffix == ".zip"], ["v2__a.zip"])
        self.assertIn("Scheduled run: removed 2 old versions", "\n".join(self.app.state.activity.last()))


if __name__ == "__main__":
    unittest.main()
