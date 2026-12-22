# SPDX-License-Identifier: GPL-3.0-or-later
"""The Follow page (build step 4): what you follow, channels, systems, Linux formats, CPU
types, collection mode and old versions to keep, saved in webui.json - and the downloads
using those choices."""

import _env  # noqa: F401  (first: paths and throwaway folders)

import json
import re
import time
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from emutracker import tracker as T
from emutracker_web import icons as icons_mod
from emutracker_web import plans
from emutracker_web.app import create_app
from emutracker_web.backend import DOWNLOAD_DEFAULTS
from emutracker_web.releases import ReleaseStore
from emutracker_web.settings import Settings

ORIGIN = {"Origin": "http://testserver"}
BOARD = {"HX-Request": "true", "HX-Target": "board"}


def asset(name, os_name, size=1000, extra=""):
    return T.Asset(name, f"https://example.org/{name}", os_name, size, sig="s-" + name, extra=extra)


RELEASE = T.Release("v2.0", "key-v2.0", [
    asset("app-2.0-windows-x64.zip", "Windows"),
    asset("app-2.0-windows-arm64.zip", "Windows"),
    asset("app-2.0-linux-x86_64.AppImage", "Linux"),
    asset("app_2.0_amd64.deb", "Linux"),
    asset("app-2.0-macos-universal.dmg", "macOS"),
    asset("app-2.0-source.tar.gz", "Other", extra="source"),
], date="2026-11-01")


class FollowTest(unittest.TestCase):
    def setUp(self):
        folder = _env.temp_dir()
        self.data, self.config = folder / "data", folder / "config"
        self.fetched = []

        def fetch(cfg, nightly):
            self.fetched.append((cfg["name"], nightly))
            return RELEASE
        patches = [mock.patch.object(T, "fetch_release", fetch),
                   mock.patch.object(T, "project_archived", return_value=False),
                   mock.patch.object(icons_mod, "_get", side_effect=OSError("offline in tests"))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        settings = Settings(user="admin", password="secret", data_dir=self.data, config_dir=self.config)
        self.app = create_app(settings)
        self.client = TestClient(self.app, base_url="http://testserver", follow_redirects=False)
        self.client.post("/signin", data={"username": "admin", "password": "secret"}, headers=ORIGIN)
        self.webui = self.config / "web" / "webui.json"

    def wait(self):
        self.app.state.checker.wait()
        self.app.state.icons.wait()

    def have(self, key, kind="emulator"):
        folder = T.folder_of(T.emulators_folder(self.data), kind) / T.table_for(kind)[key]["name"]
        (folder / "Windows").mkdir(parents=True, exist_ok=True)
        (folder / "Windows" / "old.zip").write_bytes(b"x")
        (folder / "manifest.json").write_text(json.dumps({"stable": {"files": {
            "Windows/old.zip": {"key": "key-v1", "version": "v1.0", "os": "Windows"}}}}))

    def form(self, follow=(), **extra):
        """A submitted page: follow = [(entry id, channel)], defaults for the rest."""
        data = {"kind": "emulator", "follow": [eid for eid, _ in follow],
                "os": ["Windows", "Linux"], "format": ["appimage", "archive"], "cpu": ["x64"],
                "collection": "normal", "keep_old": "3"}
        data.update({f"ch:{eid}": ch for eid, ch in follow})
        data.update(extra)
        return data

    def save(self, data):
        return self.client.post("/follow", data=data, headers=ORIGIN)

    @staticmethod
    def row(html, kind, key):
        m = re.search(rf'<tr id="f-{kind}-{key}"[^>]*>.*?</tr>', html, re.S)
        return m.group(0) if m else ""

    # -- the page --
    def test_before_saving_follows_what_is_on_disk(self):
        self.have("pcsx2")
        html = self.client.get("/follow").text
        self.assertIn("Choose what to follow", html)
        self.assertIn('href="/follow" class="tab" aria-current="page"', html)
        self.assertIn("Until you save this page", html)
        self.assertIn("checked", self.row(html, "emulator", "pcsx2"))
        self.assertNotIn("checked", self.row(html, "emulator", "dolphin"))
        for kind in ("emulator", "launcher", "tool"):
            self.assertIn(f'data-follow-panel="{kind}"', html)
        self.assertRegex(html, r'data-follow-count="emulator"><span data-n>1</span> of \d+ followed')
        # the defaults: every system, format and CPU type; normal; keep 3
        for o in T.ALL_OSES:
            self.assertIn(f'name="os" value="{o}" checked', html)
        for f in T.LINUX_FORMATS:
            self.assertIn(f'name="format" value="{f}" checked', html)
        for c in T.CPU_TYPES:
            self.assertIn(f'name="cpu" value="{c}" checked', html)
        self.assertIn('name="collection" value="normal" checked', html)
        self.assertIn('name="keep_old" value="3"', html)

    def test_tab_shown_and_channel_choices(self):
        html = self.client.get("/follow?kind=tool").text
        self.assertIn('data-follow-tab="tool" aria-current="true"', html)
        self.assertIn('<div class="follow-table" data-follow-panel="emulator" hidden>', html)
        self.assertIn('<div class="follow-table" data-follow-panel="tool">', html)
        self.assertIn('name="ch:emulator:dolphin"', html)
        self.assertNotIn('name="ch:emulator:kega_fusion"', html)    # no nightly builds
        self.assertIn(">Stable</span>", self.row(html, "emulator", "kega_fusion"))
        # nothing is checked from the internet just by showing the page
        self.wait()
        self.assertEqual(self.fetched, [])

    def test_savebar_stays_until_saved_once(self):
        # never saved: Save means something even without a change, so the bar stays
        self.assertIn('<div class="savebar" data-savebar data-keep>', self.client.get("/follow").text)

    def test_long_system_lists(self):
        html = self.client.get("/follow").text
        ares = self.row(html, "emulator", "ares")
        systems = T.table_for("emulator")["ares"]["systems"]
        self.assertIn(", ".join(systems[:3]), ares)
        self.assertIn(f"<summary>+{len(systems) - 3} more</summary>{', '.join(systems[3:])}</details>", ares)
        self.assertNotIn("<details", self.row(html, "emulator", "cemu"))          # one system
        self.assertNotIn("follow-about", self.row(html, "emulator", "cemu"))      # never cut
        tool = self.row(html, "tool", next(iter(T.table_for("tool"))))
        self.assertIn('class="follow-about"', tool)                               # one line on phones

    def test_follow_all_box(self):
        page = self.client.get("/follow").text
        for kind in ("emulator", "launcher", "tool"):
            box = re.search(rf'<input type="checkbox" data-follow-all="{kind}"[^>]*>', page).group(0)
            self.assertNotIn("name=", box)                  # only ticks the rows: never sent
            self.assertIn(" hidden", box)                   # shown by app.js (it needs scripts)
            self.assertNotIn("checked", box)
        everything = [(e.id, "stable") for e in self.app.state.backend.entries("tool")]
        self.client.post("/follow", data=self.form(everything), headers=ORIGIN)
        page = self.client.get("/follow?kind=tool").text
        self.assertRegex(page, r'data-follow-all="tool"[^>]* checked>')
        self.assertNotRegex(page, r'data-follow-all="emulator"[^>]* checked>')

    def test_status_while_checking_and_after_a_failed_check(self):
        from emutracker_web import releases
        backend, checker = self.app.state.backend, self.app.state.checker
        entry = backend.entries("emulator")[0]
        checker.store.put(entry.id, False, None, "GitHub's hourly limit reached")
        data = self.client.get("/follow/status").json()
        self.assertEqual(data["rows"][f"f-emulator-{entry.key}"][:2], ["failed", "Couldn't check"])
        self.assertFalse(data["busy"])
        self.assertFalse(checker.stale(entry.id, False))
        self.clock_skip = releases.RETRY_FAILED_AFTER + 1        # failed checks are retried soon
        with mock.patch.object(checker, "clock", return_value=time.time() + self.clock_skip):
            self.assertTrue(checker.stale(entry.id, False))
        with checker.lock:
            checker.running.add((entry.id, False))
        try:
            data = self.client.get("/follow/status").json()
            self.assertTrue(data["busy"])
            self.assertEqual(data["rows"][f"f-emulator-{entry.key}"][1], "Checking…")
            self.assertIn("data-checking", self.client.get("/follow").text)
        finally:
            with checker.lock:
                checker.running.clear()

    def test_status_from_what_is_known(self):
        self.app.state.checker.store.put("emulator:dolphin", False, RELEASE, "")
        old = T.Release("v0.9", "k", [], date="2019-01-01")
        self.app.state.checker.store.put("emulator:pcsx2", False, old, "")
        html = self.client.get("/follow").text
        self.assertIn(">Active<", self.row(html, "emulator", "dolphin"))
        self.assertRegex(self.row(html, "emulator", "pcsx2"), r">QUIET \dY\+<")
        self.assertIn("–", self.row(html, "emulator", "mgba"))     # not checked

    # -- saving --
    def test_save(self):
        self.have("pcsx2")
        self.webui.parent.mkdir(parents=True, exist_ok=True)
        self.webui.write_text(json.dumps({"theme": "dark", "follow": {"emulator:gone_now": "both"}}))
        r = self.save(self.form([("emulator:dolphin", "both"), ("tool:extract_xiso", "nightly"),
                                 ("emulator:kega_fusion", "nightly")],
                                kind="tool", collection="hoard_lite", keep_old="5"))
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/follow?kind=tool&saved=1"))
        saved = json.loads(self.webui.read_text())
        self.assertEqual(saved["theme"], "dark")                       # other settings kept
        self.assertEqual(saved["follow"], {"emulator:dolphin": "both", "tool:extract_xiso": "nightly",
                                           "emulator:kega_fusion": "stable",  # it has no nightly
                                           "emulator:gone_now": "both"})     # not in the list: kept
        self.assertEqual((saved["oses"], saved["formats"], saved["cpu"], saved["collection"], saved["keep_old"]),
                         (["Windows", "Linux"], ["appimage", "archive"], ["x64"], "hoard_lite", 5))
        html = self.client.get("/follow?kind=tool&saved=1").text
        self.assertIn("Saved.", html)
        self.assertIn('<div class="savebar" data-savebar data-just-saved>', html)   # then it hides
        self.assertIn('<div class="savebar" data-savebar>', self.client.get("/follow").text)
        self.assertNotIn("Until you save", html)
        self.assertNotIn("checked", self.row(html, "emulator", "pcsx2"))   # on disk, not followed now
        self.assertIn('value="both" selected', self.row(html, "emulator", "dolphin"))
        # the dashboard follows the saved choices, and checks what's new at once
        self.wait()
        self.assertIn(("Dolphin", True), self.fetched)
        board = self.client.get("/", headers=BOARD).text
        self.assertIn("Dolphin", board)
        self.assertNotIn("PCSX2", board)
        self.assertIn("STABLE + NIGHTLY", board)
        self.assertIn('href="/follow?kind=emulator#f-emulator-dolphin"', board)
        self.assertIn("Follow choices saved: 3 entries followed", "\n".join(self.app.state.activity.last()))
        # what downloads use
        s = self.app.state.backend.download_settings()
        self.assertEqual((s["formats"], s["cpu"], s["keep_old"]), (["appimage", "archive"], ["x64"], 5))

    def test_linux_types_saved_before_arch_packages(self):
        """webui.json from before Arch packages (Emu Tracker 1.10.0): every type ticked gets
        them too; a narrowed choice, or one saved knowing them, stays as it was."""
        backend = self.app.state.backend
        before = ["appimage", "deb", "rpm", "flatpak", "archive"]
        backend.save_webui(formats=before)
        self.assertIn("arch", backend.download_settings()["formats"])
        backend.save_webui(formats=["appimage"])
        self.assertEqual(backend.download_settings()["formats"], ["appimage"])
        backend.save_webui(formats=before, formats_known=list(T.LINUX_FORMATS))
        self.assertNotIn("arch", backend.download_settings()["formats"])
        self.assertIn('value="arch"', self.client.get("/follow").text)
        self.assertIn("Arch packages", self.client.get("/follow").text)

    def test_nothing_followed_is_a_choice(self):
        self.have("pcsx2")
        self.save(self.form([]))
        self.assertEqual(json.loads(self.webui.read_text())["follow"], {})
        board = self.client.get("/", headers=BOARD).text
        self.assertIn("You're not following anything yet", board)
        self.assertNotIn("PCSX2", board)
        self.assertNotIn("Until you choose", board)       # you have chosen

    def test_problems_are_shown_and_nothing_saved(self):
        cases = [(dict(os=[]), "Choose at least one system"),
                 (dict(format=[]), "Choose at least one Linux format"),
                 (dict(cpu=[]), "Choose at least one CPU type"),
                 (dict(keep_old="lots"), "Keep old versions: a whole number"),
                 (dict(keep_old="-1"), "Keep old versions: a whole number")]
        for extra, message in cases:
            with self.subTest(extra=extra):
                r = self.save(self.form([("emulator:dolphin", "nightly")], kind="launcher", **extra))
                self.assertEqual(r.status_code, 400)
                self.assertIn(message, r.text)
                self.assertFalse(self.webui.exists())
                # what you chose stays on the page, on the tab you were on
                self.assertIn('value="nightly" selected', self.row(r.text, "emulator", "dolphin"))
                self.assertIn('data-follow-tab="launcher" aria-current="true"', r.text)
        # no Linux: no Linux format needed
        r = self.save(self.form([], os=["Windows"], format=[]))
        self.assertEqual(r.status_code, 303)

    def test_unknown_values_dropped(self):
        self.save(self.form([("emulator:nope", "both"), ("emulator:dolphin", "weekly")],
                            os=["Windows", "Amiga"], format=["appimage", "snap"], cpu=["x64", "z80"],
                            collection="everything", kind="nowhere"))
        saved = json.loads(self.webui.read_text())
        self.assertEqual(saved["follow"], {"emulator:dolphin": "stable"})
        self.assertEqual((saved["oses"], saved["formats"], saved["cpu"], saved["collection"]),
                         (["Windows"], ["appimage"], ["x64"], "normal"))

    def test_needs_origin_and_sign_in(self):
        r = self.client.post("/follow", data=self.form([]))
        self.assertEqual(r.status_code, 403)
        self.client.post("/signout", headers=ORIGIN)
        self.assertEqual(self.client.get("/follow").status_code, 303)
        self.assertEqual(self.save(self.form([])).status_code, 401)
        self.assertFalse(self.webui.exists())

    # -- the downloads use the choices --
    def test_every_build_by_the_choices(self):
        s = dict(DOWNLOAD_DEFAULTS, oses=["Windows", "Linux"], formats=["appimage"], cpu=["x64"])
        self.assertEqual(plans.wanted_names(RELEASE, s),
                         {"app-2.0-windows-x64.zip", "app-2.0-linux-x86_64.AppImage"})
        s["formats"] = ["appimage", "deb"]
        s["cpu"] = ["arm64"]          # Linux has no ARM64 build: it gets the builds it has
        self.assertEqual(plans.wanted_names(RELEASE, s),
                         {"app-2.0-windows-arm64.zip", "app-2.0-linux-x86_64.AppImage", "app_2.0_amd64.deb"})
        s = dict(DOWNLOAD_DEFAULTS)
        everything = {a.name for a in RELEASE.assets}
        self.assertEqual(plans.wanted_names(RELEASE, s), everything - {"app-2.0-source.tar.gz"})
        self.assertEqual(plans.wanted_names(RELEASE, s, extras=True), everything)

    def test_no_build_for_another_cpu_when_part_of_a_release_is_missing(self):
        arm = T.Asset("emu-linux-aarch64.AppImage", "https://example.org/a", "Linux", 5)
        s = {"oses": ["Linux"], "formats": list(T.LINUX_FORMATS), "cpu": ["x64"], "collection": "normal"}
        path = _env.temp_dir() / "releases.json"
        for partial, names in ((True, set()), (False, {arm.name})):
            ReleaseStore(path).put("emulator:rpcs3", False, T.Release("1", "k", [arm], partial=partial), "")
            rel = ReleaseStore(path).get("emulator:rpcs3", False)["rel"]     # as after a restart
            self.assertEqual(rel.partial, partial)
            self.assertEqual(plans.wanted_names(rel, s), names)

    def test_download_question_uses_the_choices(self):
        self.save(self.form([("emulator:dolphin", "stable")], os=["Windows", "Linux"],
                            format=["appimage"], cpu=["x64"]))
        self.wait()
        r = self.client.get("/ask/download/emulator/dolphin", headers={"HX-Request": "true"})
        self.assertIn("2 files", r.text)

    def test_size_sentence(self):
        unsized = T.Release("v2.0", "key-v2.0", [asset("app-2.0-windows-x64.zip", "Windows", size=0),
                                                 asset("app-2.0-linux-x86_64.AppImage", "Linux", size=0),
                                                 asset("app-2.0-macos-universal.dmg", "macOS")])
        self.save(self.form([("emulator:dolphin", "stable")], os=["Windows", "Linux", "macOS"]))
        self.app.state.checker.store.put("emulator:dolphin", False, unsized, "")
        r = self.client.get("/ask/download/emulator/dolphin", headers={"HX-Request": "true"})
        self.assertIn("3 files, about 1000.0 B (2 of them without a published size).", r.text)
        self.save(self.form([("emulator:dolphin", "stable")], os=["Windows", "Linux"]))
        r = self.client.get("/ask/download/emulator/dolphin", headers={"HX-Request": "true"})
        self.assertIn("2 files (the site doesn&#39;t publish their sizes).", r.text)


if __name__ == "__main__":
    unittest.main()
