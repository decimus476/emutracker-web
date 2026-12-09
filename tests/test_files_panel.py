# SPDX-License-Identifier: GPL-3.0-or-later
"""The Files panel (build step 7): where an entry's files are, its current and archived files,
and Download - which hands out only the files the panel lists."""

import _env  # noqa: F401  (first: paths and throwaway folders)

import os
import unittest

from test_dashboard import CollectionCase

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


if __name__ == "__main__":
    unittest.main()
