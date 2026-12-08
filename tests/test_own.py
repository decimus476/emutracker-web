# SPDX-License-Identifier: GPL-3.0-or-later
"""Your own entries (build step 5): the Add window's check of a pasted link, Add (saved where
the desktop app and the command line keep them) and Remove."""

import _env  # noqa: F401  (first: paths and throwaway folders)

import json
import re
import threading
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from emutracker import tracker as T
from emutracker_web import icons as icons_mod
from emutracker_web import own
from emutracker_web.app import create_app
from emutracker_web.settings import Settings

ORIGIN = {"Origin": "http://testserver"}
HX = {"HX-Request": "true", **ORIGIN}


def asset(name, os_name, size=1000, extra=""):
    return T.Asset(name, f"https://example.org/{name}", os_name, size, sig="s-" + name, extra=extra)


RELEASE = T.Release("v2.0", "key-v2.0", [
    asset("berg-2.0-windows-x64.zip", "Windows"),
    asset("berg-2.0-x86_64.AppImage", "Linux"),
    asset("berg-2.0-source.tar.gz", "Other", extra="source"),
], date="2026-11-01")


def identify(text, ask=True):
    """T.identify_link without the internet: github.com/... is a project, *.zip a file."""
    if "github.com/" in text and "/releases/download/" not in text:
        return "project", {"source": "github", "repo": text.split("github.com/")[1].strip("/")}
    if text.endswith((".zip", ".7z", ".AppImage", ".exe")):
        return "file", text
    raise ValueError("that isn't a link Emu Tracker can follow")


def fetch(cfg, nightly):
    if cfg["source"] == "static":
        return T.Release("", "k", [T.Asset(u["url"].rsplit("/", 1)[1], u["url"], u["os"], 2048)
                                   for u in cfg["urls"]])
    if cfg.get("repo") == "someone/empty":
        raise OSError("HTTP Error 404: Not Found")
    return RELEASE


class OwnTest(unittest.TestCase):
    def setUp(self):
        folder = _env.temp_dir()
        self.data, self.config = folder / "data", folder / "config"
        patches = [mock.patch.object(T, "identify_link", identify),
                   mock.patch.object(T, "fetch_release", fetch),
                   mock.patch.object(T, "project_archived", return_value=False),
                   mock.patch.object(icons_mod, "_get", side_effect=OSError("offline in tests"))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.forget_custom)
        settings = Settings(user="admin", password="secret", data_dir=self.data, config_dir=self.config)
        self.app = create_app(settings)
        self.client = TestClient(self.app, base_url="http://testserver", follow_redirects=False)
        self.client.post("/signin", data={"username": "admin", "password": "secret"}, headers=ORIGIN)
        self.root = T.emulators_folder(self.data)

    @staticmethod
    def forget_custom():
        """Entries of your own stay in Emu Tracker's tables: not into the next test."""
        for kind in T.CUSTOM_FILES:
            table = T.table_for(kind)
            for key in [k for k, c in table.items() if c.get("custom")]:
                del table[key]

    def check(self, link, kind="emulator", **fields):
        r = self.client.post("/own/check", data={"kind": kind, "link": link, **fields}, headers=HX)
        self.assertEqual(r.status_code, 200)
        self.app.state.own_checks.wait()
        check_id = re.search(r'name="check" value="([^"]+)"', r.text).group(1)
        r = self.client.get(f"/own/check/{check_id}", headers=HX)
        self.assertEqual(r.status_code, 200)
        return check_id, r.text

    def saved(self, kind="emulator"):
        path = self.root / T.CUSTOM_FILES[kind]       # all three in the emulators folder
        return json.loads(path.read_text()) if path.exists() else {}

    # -- the window --
    def test_window_from_the_follow_page(self):
        page = self.client.get("/follow?kind=launcher").text
        self.assertIn('hx-get="/own/add?kind=launcher"', page)
        self.assertIn('<dialog id="modal"', page)
        r = self.client.get("/own/add?kind=launcher", headers=HX)
        self.assertIn("Add your own launcher", r.text)
        self.assertNotIn("<html", r.text)                     # a fragment for the dialog
        self.assertRegex(r.text, r'hx-post="/own/add"\s+disabled')   # Add waits for a check
        full = self.client.get("/own/add?kind=tool")           # without htmx: a page
        self.assertIn("<html", full.text)
        self.assertIn("Add your own tool", full.text)

    def test_project_found(self):
        check_id, text = self.check("https://github.com/someone/berg-emu")
        self.assertIn("Found it", text)
        self.assertIn("someone/berg-emu", text)
        self.assertIn("v2.0", text)
        self.assertIn("berg-2.0-windows-x64.zip", text)
        self.assertIn("Extra: ", text)                         # the source code, sorted apart
        self.assertIn('value="Berg Emu"', text)                # a suggested name
        self.assertIn("checked> Follow it", text)
        self.assertNotRegex(text, r'hx-post="/own/add"\s+disabled')

    def test_problem_shown(self):
        _, text = self.check("not a link at all")
        self.assertIn('class="error"', text)
        self.assertIn("That isn&#39;t a link Emu Tracker can follow.", text)
        self.assertRegex(text, r'hx-post="/own/add"\s+disabled')

    def test_project_whose_releases_cant_be_read_can_still_be_added(self):
        check_id, text = self.check("https://github.com/someone/empty")
        self.assertIn("Couldn&#39;t read its releases", text)
        r = self.client.post("/own/add", data={"check": check_id, "name": "Empty", "follow": "on"}, headers=HX)
        self.assertEqual(r.status_code, 204)

    def test_add_project_and_follow_it(self):
        check_id, _ = self.check("https://github.com/someone/berg-emu")
        r = self.client.post("/own/add", data={"check": check_id, "name": "Berg Emu",
                                               "about": "SNES, Game Boy", "follow": "on"}, headers=HX)
        self.assertEqual(r.status_code, 204)
        self.assertEqual(r.headers["HX-Redirect"], "/follow?kind=emulator&added=custom_berg_emu#f-emulator-custom_berg_emu")
        saved = self.saved()
        self.assertEqual(saved["custom_berg_emu"]["repo"], "someone/berg-emu")
        self.assertEqual(saved["custom_berg_emu"]["systems"], ["SNES", "Game Boy"])
        self.assertEqual(self.app.state.backend.followed().get("emulator:custom_berg_emu"), "stable")
        page = self.client.get("/follow?kind=emulator&added=custom_berg_emu").text
        self.assertIn("Added Berg Emu.", page)
        self.assertIn("CUSTOM", page)
        self.assertIn('href="/ask/remove/emulator/custom_berg_emu"', page)
        self.assertIn("Added your own emulator: Berg Emu", "\n".join(self.app.state.activity.last()))

    def test_add_without_following(self):
        check_id, _ = self.check("https://github.com/someone/berg-emu", kind="tool")
        r = self.client.post("/own/add", data={"check": check_id, "name": "Berg Tool", "about": "Saves"},
                             headers=ORIGIN)
        self.assertEqual(r.status_code, 303)                   # without htmx: a redirect
        self.assertNotIn("tool:custom_berg_tool", self.app.state.backend.followed())
        self.assertEqual(self.saved("tool")["custom_berg_tool"]["about"], "Saves")

    def test_add_needs_a_good_name_and_a_check(self):
        check_id, _ = self.check("https://github.com/someone/berg-emu")
        r = self.client.post("/own/add", data={"check": check_id, "name": "bad/name"}, headers=HX)
        self.assertEqual(r.status_code, 200)                   # the window again, with the problem
        self.assertIn('class="error"', r.text)
        self.assertIn('value="bad/name"', r.text)
        name = next(iter(T.EMULATORS.values()))["name"]        # a name the list already uses
        r = self.client.post("/own/add", data={"check": check_id, "name": name}, headers=HX)
        self.assertIn("already an entry called", r.text)
        r = self.client.post("/own/add", data={"check": "nope", "name": "Fine"}, headers=HX)
        self.assertIn("Check the link first.", r.text)
        self.assertEqual(self.saved(), {})

    def test_download_links(self):
        check_id, text = self.check("https://example.org/dl/berg-emu-2.1-windows-x64.zip")
        self.assertIn("That's a download", text)
        self.assertIn("berg-emu-2.1-windows-x64.zip", text)
        self.assertIn("2.0 KB", text)                          # the size the server gave
        self.assertIn('value="Berg Emu"', text)
        # another link, whose system isn't in its name: it must be picked before Add
        r = self.client.post("/own/check", data={
            "kind": "emulator", "link": "", "check": check_id, "action": "more",
            "more": "https://example.org/dl/berg.7z", "os_0": "Windows", "name": "Berg Emu",
            "about": "", "version": "2.1", "follow": "on"}, headers=HX)
        self.app.state.own_checks.wait()
        check_id = re.search(r'name="check" value="([^"]+)"', r.text).group(1)
        text = self.client.get(f"/own/check/{check_id}", headers=HX).text
        self.assertIn("berg.7z", text)
        self.assertIn('value="2.1"', text)                     # what was typed is kept
        r = self.client.post("/own/add", data={"check": check_id, "name": "Berg Emu", "os_0": "Windows"}, headers=HX)
        self.assertIn("Pick the system for berg.7z.", r.text)
        r = self.client.post("/own/add", data={"check": check_id, "name": "Berg Emu", "version": "2.1",
                                               "os_0": "Windows", "os_1": "Linux"}, headers=HX)
        self.assertEqual(r.status_code, 204)
        cfg = self.saved()["custom_berg_emu"]
        self.assertEqual(cfg["source"], "static")
        self.assertEqual(cfg["version"], "2.1")
        self.assertEqual([u["os"] for u in cfg["urls"]], ["Windows", "Linux"])

    def test_bad_download_link_blocks_add_until_removed(self):
        check_id, _ = self.check("https://example.org/a-windows.zip")
        r = self.client.post("/own/check", data={
            "kind": "emulator", "check": check_id, "action": "more",
            "more": "https://github.com/someone/berg-emu"}, headers=HX)
        self.app.state.own_checks.wait()
        check_id = re.search(r'name="check" value="([^"]+)"', r.text).group(1)
        text = self.client.get(f"/own/check/{check_id}", headers=HX).text
        self.assertIn("That&#39;s a project page, not a download", text)
        self.assertRegex(text, r'hx-post="/own/add"\s+disabled')
        r = self.client.post("/own/check", data={"kind": "emulator", "check": check_id, "action": "drop:1"},
                             headers=HX)
        self.app.state.own_checks.wait()
        check_id = re.search(r'name="check" value="([^"]+)"', r.text).group(1)
        text = self.client.get(f"/own/check/{check_id}", headers=HX).text
        self.assertNotIn("project page", text)
        self.assertNotRegex(text, r'hx-post="/own/add"\s+disabled')

    def test_checking_then_the_answer(self):
        go = threading.Event()

        def slow(cfg, nightly):
            go.wait(10)
            return RELEASE
        with mock.patch.object(T, "fetch_release", slow):
            r = self.client.post("/own/check", data={"kind": "emulator", "link": "https://github.com/a/b"},
                                 headers=HX)
            self.assertIn("Checking…", r.text)
            check_id = re.search(r'name="check" value="([^"]+)"', r.text).group(1)
            self.assertIn(f'hx-get="/own/check/{check_id}" hx-trigger="load delay:1s"', r.text)
            page = self.client.get(f"/own/check/{check_id}")            # without htmx: it reloads
            self.assertIn(f'<meta http-equiv="refresh" content="1;url=/own/check/{check_id}">', page.text)
            go.set()
            self.app.state.own_checks.wait()
        self.assertIn("Found it", self.client.get(f"/own/check/{check_id}", headers=HX).text)

    def test_project_already_on_the_list(self):
        key, cfg = next((k, c) for k, c in T.EMULATORS.items() if c.get("source") == "github")
        _, text = self.check(f"https://github.com/{cfg['repo'].upper()}/")
        self.assertIn(f"already on the list as {cfg['name']}", text)
        self.assertRegex(text, r'hx-post="/own/add"\s+disabled')

    def test_expired_check(self):
        r = self.client.get("/own/check/unknown", headers=HX)
        self.assertIn("That check has expired", r.text)

    # -- Remove --
    def test_remove_asks_then_removes_and_keeps_the_files(self):
        check_id, _ = self.check("https://github.com/someone/berg-emu")
        self.client.post("/own/add", data={"check": check_id, "name": "Berg Emu", "follow": "on"}, headers=HX)
        folder = self.root / "Berg Emu" / "Windows"
        folder.mkdir(parents=True)
        (folder / "berg.zip").write_bytes(b"x")
        r = self.client.get("/ask/remove/emulator/custom_berg_emu", headers=HX)
        self.assertIn("Remove Berg Emu?", r.text)
        self.assertIn("in emulators/Berg Emu", r.text)
        self.assertIn("Keep it", r.text)
        self.assertIn('hx-post="/own/remove/emulator/custom_berg_emu"', r.text)
        self.assertNotIn("hx-include", r.text)
        r = self.client.post("/own/remove/emulator/custom_berg_emu", headers=HX)
        self.assertEqual(r.status_code, 204)
        self.assertIn("removed=Berg+Emu", r.headers["HX-Redirect"])
        self.assertEqual(self.saved(), {})
        self.assertNotIn("custom_berg_emu", T.EMULATORS)
        self.assertNotIn("emulator:custom_berg_emu", self.app.state.backend.followed())
        self.assertTrue((folder / "berg.zip").exists())
        self.assertIn("Removed Berg Emu: its files stay", self.client.get("/follow?removed=Berg+Emu").text)

    def test_only_own_entries_can_be_removed(self):
        key = next(iter(T.EMULATORS))
        self.assertEqual(self.client.get(f"/ask/remove/emulator/{key}", headers=HX).status_code, 404)
        self.assertEqual(self.client.post(f"/own/remove/emulator/{key}", headers=HX).status_code, 404)
        self.assertIn(key, T.EMULATORS)

    def test_needs_origin_and_sign_in(self):
        r = self.client.post("/own/check", data={"kind": "emulator", "link": "x"})
        self.assertEqual(r.status_code, 403)
        anon = TestClient(self.app, base_url="http://testserver", follow_redirects=False)
        self.assertEqual(anon.get("/own/add").status_code, 303)

    # -- entries added elsewhere --
    def test_entries_added_by_the_desktop_app_show_up(self):
        T.add_custom_emulator(self.root, {"name": "Elsewhere", "source": "github", "repo": "a/b"}, "launcher")
        self.forget_custom()                       # as if another program had written the file
        page = self.client.get("/follow?kind=launcher").text
        self.assertIn("Elsewhere", page)
        (self.root / T.CUSTOM_FILES["launcher"]).write_text("{}")
        page = self.client.get("/follow?kind=launcher").text
        self.assertNotIn("Elsewhere", page)


class SuggestNameTest(unittest.TestCase):
    def test_names(self):
        self.assertEqual(own.suggest_name("berg-emu"), "Berg Emu")
        self.assertEqual(own.suggest_name("PCSX2"), "PCSX2")
        self.assertEqual(own.suggest_name("berg-emu-2.1-windows-x64.zip"), "Berg Emu")
        self.assertEqual(own.suggest_name("Berg_Setup.exe"), "Berg")
        self.assertEqual(own.suggest_name(""), "")

    def test_spelling_from_the_files(self):
        checks = own.Checks()
        rel = T.Release("0.10.5", "k", [asset("mGBA-0.10.5-win64.7z", "Windows")])
        with mock.patch.object(T, "identify_link", identify), \
                mock.patch.object(T, "fetch_release", return_value=rel):
            c = checks.start("emulator", "https://github.com/someone/mgba")
            checks.wait()
        self.assertEqual(c.name, "mGBA")


if __name__ == "__main__":
    unittest.main()
