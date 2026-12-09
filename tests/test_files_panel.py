# SPDX-License-Identifier: GPL-3.0-or-later
"""The Files panel: where an entry's files are, its current and archived files, Download -
which hands out only the files the panel lists - and Delete / Delete all files, which ask
first and delete only listed files (through Emu Tracker's own T.delete_file / T.delete_all)."""

import _env  # noqa: F401  (first: paths and throwaway folders)

import json
import os
import unittest
from unittest import mock

from test_dashboard import ORIGIN, CollectionCase

from emutracker import tracker as T
from emutracker_web import files


class FilesPanelTest(CollectionCase):
    def setUp(self):
        super().setUp()
        self.folder = self.have("pcsx2", stable={"Windows/pcsx2-v2.6.7z": "v2.6"},
                                nightly={"Windows/nightly/pcsx2-dev.7z": "v2.7-dev"})
        arch = self.folder / "Windows" / "_archive"
        arch.mkdir()
        (arch / "v2.4__pcsx2-v2.4.7z").write_bytes(b"o" * 20)
        (arch / "v2.5__pcsx2-v2.5.7z").write_bytes(b"n" * 30)
        os.utime(arch / "v2.4__pcsx2-v2.4.7z", (1000, 1000))     # v2.5 is the newer one
        (arch / T.ARCHIVE_SUMS).write_text("")
        (self.data / "secret.txt").write_text("not for downloading")
        self.start()

    def test_panel(self):
        r = self.client.get("/files/emulator/pcsx2", headers={"HX-Request": "true"})
        self.assertEqual(r.status_code, 200)
        html = r.text
        self.assertIn("PCSX2 files</h2>", html)
        self.assertIn("<code>emulators/PCSX2</code>", html)
        self.assertIn("Current version · <span>v2.6</span>", html)
        self.assertIn("Current nightly build · <span>v2.7-dev</span>", html)
        self.assertIn("Windows/pcsx2-v2.6.7z", html)
        self.assertIn("Older versions (_archive)", html)
        self.assertLess(html.index(">v2.5<"), html.index(">v2.4<"))        # newest first
        self.assertIn("Windows/pcsx2-v2.4.7z", html)
        self.assertNotIn(T.ARCHIVE_SUMS, html)
        self.assertIn("/files/emulator/pcsx2/get?path=Windows/_archive/v2.4__pcsx2-v2.4.7z", html)
        # the tile's Files button opens it
        self.follow({"emulator:pcsx2": "both"})
        self.assertIn('hx-get="/files/emulator/pcsx2"', self.tile(self.checked(), "PCSX2"))

    def test_page_without_scripts(self):
        r = self.client.get("/files/emulator/pcsx2")
        self.assertEqual(r.status_code, 200)
        self.assertIn("← Back", r.text)

    def test_download(self):
        r = self.client.get("/files/emulator/pcsx2/get", params={"path": "Windows/pcsx2-v2.6.7z"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, b"x" * 10)
        self.assertIn('attachment; filename="pcsx2-v2.6.7z"', r.headers["content-disposition"])
        r = self.client.get("/files/emulator/pcsx2/get",
                            params={"path": "Windows/_archive/v2.5__pcsx2-v2.5.7z"})
        self.assertEqual(r.content, b"n" * 30)

    def test_only_listed_files(self):
        for path in ("../../secret.txt", "/etc/passwd", "manifest.json", "Windows/_archive/" + T.ARCHIVE_SUMS,
                     "Windows\\pcsx2-v2.6.7z", "", "Windows/../Windows/pcsx2-v2.6.7z"):
            r = self.client.get("/files/emulator/pcsx2/get", params={"path": path})
            self.assertEqual(r.status_code, 404, path)
        r = self.client.get("/files/emulator/nosuch/get", params={"path": "a"})
        self.assertEqual(r.status_code, 404)

    def test_no_links_out(self):
        # a link inside the folder pointing elsewhere is neither listed nor served
        os.symlink(self.data / "secret.txt", self.folder / "Windows" / "_archive" / "v1__evil.7z")
        html = self.client.get("/files/emulator/pcsx2", headers={"HX-Request": "true"}).text
        self.assertNotIn("evil", html)
        r = self.client.get("/files/emulator/pcsx2/get", params={"path": "Windows/_archive/v1__evil.7z"})
        self.assertEqual(r.status_code, 404)

    def test_needs_sign_in(self):
        self.client.cookies.clear()
        r = self.client.get("/files/emulator/pcsx2/get", params={"path": "Windows/pcsx2-v2.6.7z"})
        self.assertNotEqual(r.status_code, 200)

    def test_nothing_yet(self):
        html = self.client.get("/files/emulator/dolphin", headers={"HX-Request": "true"}).text
        self.assertIn("Nothing downloaded yet", html)
        self.assertIn("<code>emulators/Dolphin</code>", html)

    def test_server_path(self):
        entry = self.app.state.backend.entry("emulator", "pcsx2")
        shown = files.listing(entry, self.app.state.backend.root, self.data,
                              {str(self.data): "/mnt/user/data/software/emulation"})
        self.assertEqual(shown.on_server, "/mnt/user/data/software/emulation/emulators/PCSX2")


HX = {"HX-Request": "true"}
OLD = "Windows/_archive/v2.4__pcsx2-v2.4.7z"


class DeleteTest(CollectionCase):
    """Delete in the Files window."""

    def setUp(self):
        super().setUp()
        self.folder = self.have("pcsx2", stable={"Windows/pcsx2-v2.6.7z": "v2.6",
                                                 "Linux/pcsx2-v2.6.AppImage": "v2.6"})
        arch = self.folder / "Windows" / "_archive"
        arch.mkdir()
        (arch / "v2.4__pcsx2-v2.4.7z").write_bytes(b"o" * 20)
        T.write_sums(arch, {"v2.4__pcsx2-v2.4.7z": "0" * 64})
        (self.data / "secret.txt").write_text("keep me")

    def webui(self, **data):
        (self.config / "web").mkdir(parents=True, exist_ok=True)
        (self.config / "web" / "webui.json").write_text(json.dumps(data))

    def ask(self, url):
        r = self.client.get(url, headers=HX)
        self.assertEqual(r.status_code, 200)
        return r.text

    def post(self, url, **data):
        return self.client.post(url, data=data, headers={**ORIGIN, **HX})

    def test_buttons(self):
        self.start()
        html = self.ask("/files/emulator/pcsx2")
        self.assertIn('hx-get="/ask/delete-file/emulator/pcsx2?path=Windows/_archive/v2.4__pcsx2-v2.4.7z"', html)
        self.assertIn('class="btn btn-del files-del"', html)
        self.assertIn('hx-get="/ask/delete-all/emulator/pcsx2"', html)
        self.assertIn(">Delete all files</a>", html)
        self.assertIn("Delete removes a file from the server (it asks first).", html)
        # nothing to delete: no Delete all
        self.assertNotIn("Delete all files", self.ask("/files/emulator/dolphin"))

    def test_ask_one(self):
        self.webui(follow={"emulator:pcsx2": "stable"})
        self.start()
        html = self.ask(f"/ask/delete-file/emulator/pcsx2?path={OLD}")
        self.assertIn("Delete pcsx2-v2.4.7z?", html)
        self.assertIn("An older version of PCSX2 (v2.4, in Windows/_archive), 20.0 B. It&#39;s deleted "
                      "from the server for good; this can&#39;t be undone.", html)
        self.assertIn('hx-post="/files/emulator/pcsx2/delete"', html)
        self.assertIn(f'name="path" value="{OLD}"', html)
        self.assertNotIn("data-close-modal", html)              # the answer is the Files window
        self.assertIn('hx-get="/files/emulator/pcsx2" hx-target="#modal"', html)   # Cancel: back
        html = self.ask("/ask/delete-file/emulator/pcsx2?path=Windows/pcsx2-v2.6.7z")
        self.assertIn("The current PCSX2 v2.6 (in Windows), 10.0 B.", html)
        self.assertIn("Your collection is Normal, so it stays deleted", html)
        for path in ("../../secret.txt", "manifest.json", "Windows/_archive/" + T.ARCHIVE_SUMS, ""):
            r = self.client.get("/ask/delete-file/emulator/pcsx2", params={"path": path}, headers=HX)
            self.assertEqual(r.status_code, 404, path)

    def test_delete_one(self):
        self.start()
        r = self.post("/files/emulator/pcsx2/delete", path=OLD)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("HX-Trigger"), "files-changed")
        self.assertIn("Deleted pcsx2-v2.4.7z (PCSX2, v2.4, 20.0 B).", r.text)
        self.assertIn("PCSX2 files</h2>", r.text)               # the window, without it
        self.assertNotIn("v2.4__", r.text)
        self.assertFalse((self.folder / OLD).exists())
        self.assertFalse((self.folder / "Windows" / "_archive").exists())     # empty: gone too
        # a current file: out of the manifest as well
        self.post("/files/emulator/pcsx2/delete", path="Windows/pcsx2-v2.6.7z")
        self.assertFalse((self.folder / "Windows" / "pcsx2-v2.6.7z").exists())
        manifest = T.load_manifest(self.folder)
        self.assertEqual(list(T.channel_state(manifest, "stable")["files"]), ["Linux/pcsx2-v2.6.AppImage"])
        self.assertIn("Deleted pcsx2-v2.6.7z", self.client.get("/").text)    # in the activity log

    def test_only_listed_files(self):
        self.start()
        for path in ("../../secret.txt", "/etc/passwd", "manifest.json", "Windows\\pcsx2-v2.6.7z"):
            r = self.post("/files/emulator/pcsx2/delete", path=path)
            self.assertIn("isn&#39;t in the collection any more", r.text, path)
        self.assertTrue((self.data / "secret.txt").exists())
        self.assertTrue((self.folder / "manifest.json").exists())
        # without signing in: nothing
        self.client.cookies.clear()
        self.client.post("/files/emulator/pcsx2/delete", data={"path": OLD}, headers=ORIGIN)
        self.assertTrue((self.folder / OLD).exists())

    def test_not_while_downloading(self):
        self.start()
        with mock.patch.object(self.app.state.downloads, "active_for", return_value=True):
            html = self.ask(f"/ask/delete-file/emulator/pcsx2?path={OLD}")
            self.assertIn("PCSX2 is downloading. Wait for it to finish", html)
            self.assertNotIn("hx-post", html)
            self.assertIn("PCSX2 is downloading", self.ask("/ask/delete-all/emulator/pcsx2"))
            r = self.post("/files/emulator/pcsx2/delete", path=OLD)
            self.assertIn("PCSX2 is downloading", r.text)
            self.post("/files/emulator/pcsx2/delete-all")
        self.assertTrue((self.folder / OLD).exists())
        self.assertTrue((self.folder / "Windows" / "pcsx2-v2.6.7z").exists())

    def test_collection_busy(self):
        self.start()
        with mock.patch.object(T, "delete_file", side_effect=T.FolderBusy()):
            r = self.post("/files/emulator/pcsx2/delete", path=OLD)
        self.assertIn("Another copy of Emu Tracker", r.text)
        self.assertIn('class="notice notice-bad files-problem"', r.text)
        self.assertTrue((self.folder / OLD).exists())

    def test_ask_all(self):
        self.webui(follow={"emulator:pcsx2": "stable"})
        self.start()
        html = self.ask("/ask/delete-all/emulator/pcsx2")
        self.assertIn("Delete all PCSX2 files?", html)
        self.assertIn('<strong>Current version</strong><span class="muted">v2.6</span>'
                      '<span class="ask-size">2 files · 20.0 B</span>', html)
        self.assertIn('<strong>Older versions (_archive)</strong><span class="muted">v2.4</span>'
                      '<span class="ask-size">1 file · 20.0 B</span>', html)
        self.assertIn("freeing 40.0 B. This can&#39;t be undone.", html)
        self.assertIn("You still follow PCSX2. Your collection is Normal, so they stay deleted", html)
        self.assertIn(">Delete and stop following</button>", html)
        self.assertLess(html.index("Delete and stop following"), html.index(">Cancel<"))
        self.assertLess(html.index(">Cancel<"), html.index(">Delete files<"))
        # a data hoard brings them back
        self.webui(follow={"emulator:pcsx2": "stable"}, collection="hoard")
        html = self.ask("/ask/delete-all/emulator/pcsx2")
        self.assertIn("Your collection is a data hoard, so Update all and the daily run", html)
        # not followed: nothing brings them back, nothing to stop following
        self.webui(follow={})
        html = self.ask("/ask/delete-all/emulator/pcsx2")
        self.assertIn("You don&#39;t follow PCSX2", html)
        self.assertNotIn("Delete and stop following", html)
        # the Follow page not saved yet: what's on disk is followed
        (self.config / "web" / "webui.json").unlink()
        html = self.ask("/ask/delete-all/emulator/pcsx2")
        self.assertIn("Until the Follow page is saved", html)
        self.assertNotIn("Delete and stop following", html)

    def test_delete_all(self):
        self.webui(follow={"emulator:pcsx2": "stable", "emulator:dolphin": "stable"})
        self.start()
        r = self.post("/files/emulator/pcsx2/delete-all")
        self.assertIn("Deleted all PCSX2 files (3 files, 40.0 B).", r.text)
        self.assertIn("Nothing downloaded yet", r.text)
        self.assertFalse(self.folder.exists())
        self.assertTrue((self.data / "secret.txt").exists())
        follow = json.loads((self.config / "web" / "webui.json").read_text())["follow"]
        self.assertIn("emulator:pcsx2", follow)                 # still followed
        self.assertIn('hx-get="/ask/download/emulator/pcsx2"', self.tile(self.checked(), "PCSX2"))

    def test_delete_all_and_unfollow(self):
        self.webui(follow={"emulator:pcsx2": "stable", "emulator:dolphin": "stable"})
        self.start()
        r = self.post("/files/emulator/pcsx2/delete-all", unfollow="1")
        self.assertIn("PCSX2 is no longer followed", r.text)
        follow = json.loads((self.config / "web" / "webui.json").read_text())["follow"]
        self.assertEqual(follow, {"emulator:dolphin": "stable"})

    def test_page_without_scripts(self):
        self.start()
        r = self.client.get(f"/ask/delete-file/emulator/pcsx2?path={OLD}")
        self.assertIn('<a class="btn btn-ghost" href="/files/emulator/pcsx2">Cancel</a>', r.text)
        r = self.client.post("/files/emulator/pcsx2/delete", data={"path": OLD}, headers=ORIGIN)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "/files/emulator/pcsx2")
        self.assertFalse((self.folder / OLD).exists())

    def test_board_redraws(self):
        self.start()
        self.assertIn('files-changed from:body" hx-target="this"', self.client.get("/").text)


if __name__ == "__main__":
    unittest.main()
