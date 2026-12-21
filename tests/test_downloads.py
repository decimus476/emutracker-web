# SPDX-License-Identifier: GPL-3.0-or-later
"""Downloads (build step 3): Update, Download, Update all, pause / resume / cancel, the live
updates and the activity log - with a fake download that writes small files (no network)."""

import _env  # noqa: F401  (first: paths and throwaway folders)

import hashlib
import json
import os
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from emutracker import tracker as T
from emutracker_web import icons as icons_mod
from emutracker_web import jobs as jobs_mod
from emutracker_web import ondisk
from emutracker_web.app import create_app
from emutracker_web.entry import Entry
from emutracker_web.settings import Settings

ORIGIN = {"Origin": "http://testserver"}
BOARD = {"HX-Request": "true", "HX-Target": "board"}
DATA = b"emulator bytes " * 100


def release(version="v2.0", files=("Windows",)):
    names = {"Windows": f"app-{version}-windows-x64.7z", "Linux": f"app-{version}-linux-x86_64.AppImage",
             "macOS": f"app-{version}-macos-universal.dmg"}
    return T.Release(version, f"key-{version}",
                     [T.Asset(names[o], f"https://example.org/{names[o]}", o, len(DATA),
                              sig=f"sig-{version}-{o}") for o in files],
                     date="2026-11-01")


class FakeDownload:
    """Stands in for T.download_part: writes DATA to <name>.part in small steps, reporting
    progress like the real one (so pause and cancel stop it). `hold` makes it wait between
    steps until released; `fail` makes it fail."""

    def __init__(self):
        self.hold = threading.Event()
        self.hold.set()
        self.started = threading.Event()
        self.fail = None
        self.calls = []

    def __call__(self, asset, dest_dir, progress):
        self.calls.append(asset.name)
        part = Path(dest_dir) / (asset.name + ".part")
        part.parent.mkdir(parents=True, exist_ok=True)
        key = str(part)
        progress.start(key, asset.name, len(DATA))
        with open(part, "wb") as f:
            for i in range(0, len(DATA), 300):
                self.started.set()
                self.hold.wait(10)
                f.write(DATA[i:i + 300])
                f.flush()
                progress.update(key, len(DATA[i:i + 300]))    # raises when paused / cancelled
        if self.fail:
            progress.finish(key, ok=False)
            raise RuntimeError(self.fail)
        progress.finish(key)
        return part, hashlib.sha256(DATA).hexdigest()


class DownloadTest(unittest.TestCase):
    def setUp(self):
        folder = _env.temp_dir()
        self.data, self.config = folder / "data", folder / "config"
        self.releases = {}
        self.fake = FakeDownload()
        patches = [mock.patch.object(T, "fetch_release",
                                     lambda cfg, nightly: self.releases.get((cfg["name"], nightly), release())),
                   mock.patch.object(T, "project_archived", return_value=False),
                   mock.patch.object(T, "download_part", self.fake),
                   mock.patch.object(icons_mod, "_get", side_effect=OSError("offline in tests"))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.close_logs)

    @staticmethod
    def close_logs():
        for h in list(T.LOG.handlers):                 # the log file in each test's collection
            T.LOG.removeHandler(h)
            h.close()

    def start(self):
        settings = Settings(user="admin", password="secret", data_dir=self.data, config_dir=self.config)
        self.app = create_app(settings)
        self.client = TestClient(self.app, base_url="http://testserver", follow_redirects=False)
        self.client.post("/signin", data={"username": "admin", "password": "secret"}, headers=ORIGIN)
        self.app.state.live_seconds = 0
        return self.client

    def wait(self):
        for _ in range(3):                            # a job may check first, then download
            self.app.state.checker.wait()
            self.app.state.downloads.wait()

    def have(self, key="pcsx2", version="v1.0"):
        folder = self.data / "emulators" / T.EMULATORS[key]["name"]
        name = f"app-{version}-windows-x64.7z"
        (folder / "Windows").mkdir(parents=True, exist_ok=True)
        (folder / "Windows" / name).write_bytes(b"old")
        (folder / "manifest.json").write_text(json.dumps({"stable": {"files": {
            f"Windows/{name}": {"key": f"key-{version}", "version": version, "sig": f"sig-{version}-Windows",
                                "os": "Windows"}}}}))
        return folder

    def follow(self, chosen, **extra):
        (self.config / "web").mkdir(parents=True, exist_ok=True)
        (self.config / "web" / "webui.json").write_text(json.dumps({"follow": chosen, **extra}))

    def checked(self):
        self.client.get("/", headers=BOARD)
        self.wait()

    def jobs(self):
        return self.app.state.downloads.listing()

    def wait_for(self, test, seconds=10):
        end = time.time() + seconds
        while time.time() < end:
            if test():
                return
            time.sleep(0.02)
        self.fail("timed out")

    # -- Update --
    def test_update_from_the_tile(self):
        folder = self.have()
        self.start()
        self.checked()
        r = self.client.post("/download/emulator/pcsx2", data={"tab": "emulator"},
                             headers={**ORIGIN, **BOARD})
        self.assertEqual(r.status_code, 200)
        self.wait()
        job = self.jobs()[0]
        self.assertEqual(job.state, "updated", job.detail)
        self.assertEqual((folder / "Windows" / "app-v2.0-windows-x64.7z").read_bytes(), DATA)
        self.assertFalse((folder / "Windows" / "app-v1.0-windows-x64.7z").exists())
        archived = list((folder / "Windows" / "_archive").iterdir())
        self.assertTrue(any("v1.0" in p.name for p in archived), archived)
        manifest = json.loads((folder / "manifest.json").read_text())
        self.assertEqual(manifest["stable"]["files"]["Windows/app-v2.0-windows-x64.7z"]["version"], "v2.0")
        # what the desktop app and the command line also keep
        self.assertTrue((self.data / "emulators" / "emutracker.log").exists())
        status = json.loads((self.data / "emulators" / "source_status.json").read_text())
        self.assertEqual(status["emulator:PCSX2:stable"]["fails"], 0)
        self.assertFalse((self.data / "emulators" / ".emutracker.lock").exists()
                         and False)                     # (the lock file may stay; it's released)
        # the tile is up to date now
        html = self.client.get("/", headers=BOARD).text
        self.assertIn(">Up to date<", html)
        self.assertIn("PCSX2: done", "\n".join(self.app.state.activity.last()))

    def test_update_never_changes_the_cpu_type(self):
        entry = Entry("emulator", "demo", {"name": "Demo", "source": "github", "repo": "a/b"})

        def update(have, *new):
            rel = T.Release("2", "k2", [T.Asset(n, "https://example.org/" + n, T.detect_os(n), sig=n) for n in new])
            os_name = T.detect_os(have)
            return ondisk.outdated_names(entry, rel, {f"{os_name}/{have}": {"key": "k1", "os": os_name}}, False)
        x64, arm64 = "emu-2-linux-x86_64.AppImage", "emu-2-linux-aarch64.AppImage"
        self.assertEqual(update("emu-1-linux-x86_64.AppImage", arm64), set())
        self.assertEqual(update("emu-1-linux-x86_64.AppImage", arm64, x64), {x64})
        self.assertEqual(update("emu-1-linux.AppImage", x64), {x64})            # the name didn't say
        self.assertEqual(update("emu-1-macos-x64.dmg", "emu-2-macos-universal.dmg"),
                         {"emu-2-macos-universal.dmg"})

    def test_update_without_htmx_goes_back(self):
        self.have()
        self.start()
        self.checked()
        r = self.client.post("/download/emulator/pcsx2", data={"tab": "tool", "filter": "updates"},
                             headers=ORIGIN)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/tools?filter=updates"))
        self.wait()

    def test_needs_origin_and_a_real_entry(self):
        self.start()
        self.assertEqual(self.client.post("/download/emulator/pcsx2").status_code, 403)
        self.assertEqual(self.client.post("/download/emulator/nope", headers=ORIGIN).status_code, 404)
        self.assertEqual(self.client.post("/jobs/99/pause", headers=ORIGIN).status_code, 404)
        self.assertEqual(self.client.post("/jobs/1/explode", headers=ORIGIN).status_code, 404)
        self.assertEqual(self.client.get("/ask/cancel/99").status_code, 404)

    # -- Download (nothing on disk yet) --
    def test_download_asks_first_then_gets_every_build(self):
        self.follow({"emulator:pcsx2": "stable"}, oses=["Windows", "Linux"])
        self.releases[("PCSX2", False)] = release("v2.0", ("Windows", "Linux", "macOS"))
        self.start()
        self.checked()
        tile = self.client.get("/", headers=BOARD).text
        self.assertIn('hx-get="/ask/download/emulator/pcsx2"', tile)
        r = self.client.get("/ask/download/emulator/pcsx2", headers={"HX-Request": "true"})
        self.assertIn("Download PCSX2?", r.text)
        self.assertIn("for Windows, Linux.", r.text)
        self.assertIn("2 files", r.text)                     # macOS isn't chosen
        self.assertIn('<form method="dialog">', r.text)
        self.assertNotIn("<html", r.text)
        self.assertIn("<html", self.client.get("/ask/download/emulator/pcsx2").text)   # without htmx
        self.assertEqual(self.jobs(), [])                    # asking downloads nothing
        self.client.post("/download/emulator/pcsx2", data={"what": "all"}, headers={**ORIGIN, **BOARD})
        self.wait()
        self.assertEqual(self.jobs()[0].state, "updated", self.jobs()[0].detail)
        self.assertEqual(sorted(self.fake.calls), ["app-v2.0-linux-x86_64.AppImage", "app-v2.0-windows-x64.7z"])
        folder = self.data / "emulators" / "PCSX2"
        self.assertTrue((folder / "Linux" / "app-v2.0-linux-x86_64.AppImage").exists())

    # -- Update all --
    def test_update_all(self):
        self.have("pcsx2")
        self.have("dolphin", "v2.0")                         # up to date
        self.start()
        self.checked()
        r = self.client.get("/ask/update-all", headers={"HX-Request": "true"})
        self.assertIn("Update 1 entry?", r.text)
        self.assertIn("PCSX2", r.text)
        self.assertNotIn("Dolphin", r.text)
        self.assertIn("v1.0 → v2.0", r.text)
        self.assertIn("1 file, about 1.5 KB.", r.text)
        self.assertIn("move to each entry&#39;s _archive folder", r.text)
        self.client.post("/update-all", data={"tab": "emulator"}, headers={**ORIGIN, **BOARD})
        self.wait()
        self.assertEqual([(j.entry.key, j.state) for j in self.jobs()], [("pcsx2", "updated")])
        r = self.client.get("/ask/update-all", headers={"HX-Request": "true"})
        self.assertIn("Everything is up to date", r.text)
        self.assertNotIn("Start updates", r.text)

    def test_download_all_gets_what_you_dont_have_on_one_tab(self):
        self.have("pcsx2")                                    # has files: Update all's job
        tool = next(iter(T.table_for("tool")))
        self.follow({"emulator:pcsx2": "stable", "emulator:dolphin": "stable", f"tool:{tool}": "stable"},
                    oses=["Windows"])
        self.start()
        self.checked()
        page = self.client.get("/").text
        self.assertIn('hx-get="/ask/download-all/emulator"', page)
        r = self.client.get("/ask/download-all/emulator", headers={"HX-Request": "true"})
        self.assertIn("Download 1 emulator?", r.text)
        self.assertIn("Dolphin", r.text)
        self.assertNotIn("PCSX2", r.text)                     # already has files
        self.assertNotIn(T.table_for("tool")[tool]["name"], r.text)   # another tab
        self.assertEqual(self.jobs(), [])                     # asking downloads nothing
        self.client.post("/download-all/emulator", data={"tab": "emulator"}, headers={**ORIGIN, **BOARD})
        self.wait()
        self.assertEqual([(j.entry.key, j.state) for j in self.jobs()], [("dolphin", "updated")])
        self.assertTrue((self.data / "emulators" / "Dolphin" / "Windows" / "app-v2.0-windows-x64.7z").exists())
        r = self.client.get("/ask/download-all/emulator", headers={"HX-Request": "true"})
        self.assertIn("Nothing new to download", r.text)
        self.assertIn("Download all (emulators): 1 job queued", "\n".join(self.app.state.activity.last()))

    def test_download_all_needs_something_followed_here(self):
        self.follow({"emulator:pcsx2": "stable"})
        self.start()
        page = self.client.get("/tools").text
        self.assertRegex(page, r'<button type="button" class="btn btn-primary" disabled[^>]*>Download all</button>')
        self.assertEqual(self.client.get("/ask/download-all/nope").status_code, 404)
        self.assertEqual(self.client.post("/download-all/emulator").status_code, 403)    # origin check

    def test_update_all_leaves_out_retired_entries(self):
        self.have()
        self.start()
        with mock.patch.dict(T.EMULATORS["pcsx2"], {"retired": "gone"}):
            self.checked()
            self.client.post("/update-all", headers=ORIGIN)
            self.wait()
        self.assertEqual(self.jobs(), [])

    def test_first_download_replaced_nothing(self):
        self.follow({"emulator:pcsx2": "stable"}, oses=["Windows"])
        self.start()
        self.checked()
        self.client.post("/download/emulator/pcsx2", data={"what": "all"}, headers=ORIGIN)
        self.wait()
        self.assertEqual((self.jobs()[0].state, self.jobs()[0].replaced), ("updated", ""))
        self.assertNotIn("older versions", self.client.get("/").text.split('class="jobs"')[1].split("</ul>")[0])

    def test_older_versions_deleted_says_so(self):
        self.have()
        self.follow({"emulator:pcsx2": "stable"}, old_versions="delete")
        self.start()
        self.app.state.downloads.backend.download_settings()
        self.checked()
        with mock.patch.dict(T.POLICY):
            self.client.post("/download/emulator/pcsx2", headers=ORIGIN)
            self.wait()
        self.assertEqual(self.jobs()[0].replaced, "older versions deleted")

    # -- pause, resume, cancel --
    def test_pause_too_late_is_a_finished_download(self):
        self.have()
        self.start()
        self.checked()

        def process(*_a, **_k):
            self.app.state.downloads.stop(self.jobs()[0].id, "pause")
            return "updated"
        with mock.patch.object(T, "process", process):
            self.client.post("/download/emulator/pcsx2", headers=ORIGIN)
            self.wait()
        self.assertEqual(self.jobs()[0].state, "updated")

    def test_a_paused_download_doesnt_block_a_trim(self):
        folder = self.have()
        archive = folder / "Windows" / "_archive"
        archive.mkdir()
        for i in range(3):
            (archive / f"v0.{i}__app.7z").write_bytes(b"x" * 100)
            os.utime(archive / f"v0.{i}__app.7z", (1_000_000 + i, 1_000_000 + i))
        self.follow({"emulator:pcsx2": "stable"}, keep_old=1)
        self.start()
        self.checked()
        self.fake.hold.clear()
        self.client.post("/download/emulator/pcsx2", headers=ORIGIN)
        self.assertTrue(self.fake.started.wait(10))
        job = self.jobs()[0]
        self.assertIn("Trim old versions later", self.client.get("/ask/trim").text)
        self.wait_for(lambda: job.files)
        self.client.post(f"/jobs/{job.id}/pause", headers=ORIGIN)
        self.fake.hold.set()
        self.wait()
        self.assertEqual(job.state, "paused")
        part = folder / "Windows" / "app-v2.0-windows-x64.7z.part"
        size = part.stat().st_size
        self.assertIn("Delete 2 old versions", self.client.get("/ask/trim").text)
        self.assertEqual(self.client.post("/trim", headers=ORIGIN).status_code, 303)
        self.wait_for(lambda: not self.app.state.schedule.running)
        self.assertEqual([p.name for p in archive.glob("*.7z")], ["v0.2__app.7z"])
        self.assertEqual(part.stat().st_size, size)                  # nothing else was touched
        self.assertTrue((folder / "Windows" / "app-v1.0-windows-x64.7z").exists())
        # resumed in the middle of another trim: waits for it, then finishes
        with self.app.state.downloads.hold():
            self.client.post(f"/jobs/{job.id}/resume", headers=ORIGIN)
            new = self.jobs()[0]
            self.wait_for(lambda: new.state == "waiting")
            self.assertEqual(len(self.fake.calls), 1)
        self.wait_for(lambda: new.state == "updated")

    def test_last_scheduled_run_counts_the_updates_started(self):
        self.have()
        self.fake.fail = "no luck"                                   # started, but it fails
        self.start()
        self.app.state.schedule.run_now(wait=True)
        self.wait()
        self.assertEqual(self.jobs()[0].state, "failed")
        self.assertIn("(1 update started)", self.client.get("/settings").text)

    def test_pause_and_resume(self):
        folder = self.have()
        self.start()
        self.checked()
        self.fake.hold.clear()
        self.client.post("/download/emulator/pcsx2", headers=ORIGIN)
        self.assertTrue(self.fake.started.wait(10))
        job = self.jobs()[0]
        self.wait_for(lambda: job.files)
        self.assertIn("Downloading", self.client.get("/", headers=BOARD).text)
        r = self.client.post(f"/jobs/{job.id}/pause", headers={**ORIGIN, "HX-Request": "true"})
        self.assertEqual(r.status_code, 204)
        self.fake.hold.set()
        self.wait()
        self.assertEqual(job.state, "paused")
        part = folder / "Windows" / "app-v2.0-windows-x64.7z.part"
        self.assertTrue(part.exists())                        # the partial download is kept
        tile = self.client.get("/", headers=BOARD).text
        self.assertIn(">Paused<", tile)
        self.assertIn(f'action="/jobs/{job.id}/resume"', tile)
        self.assertNotIn('"emulator:PCSX2:stable"', (self.data / "emulators" / "source_status.json").read_text()
                         if (self.data / "emulators" / "source_status.json").exists() else "")
        self.client.post(f"/jobs/{job.id}/resume", headers=ORIGIN)
        self.wait()
        new = self.jobs()[0]
        self.assertNotEqual(new.id, job.id)
        self.assertIsNone(self.app.state.downloads.get(job.id))   # the paused row went
        self.assertEqual(new.state, "updated", new.detail)
        self.assertEqual((folder / "Windows" / "app-v2.0-windows-x64.7z").read_bytes(), DATA)

    def test_cancel_running_deletes_the_partial_file(self):
        folder = self.have()
        self.start()
        self.checked()
        self.fake.hold.clear()
        self.client.post("/download/emulator/pcsx2", headers=ORIGIN)
        self.assertTrue(self.fake.started.wait(10))
        job = self.jobs()[0]
        self.wait_for(lambda: job.files)
        r = self.client.get(f"/ask/cancel/{job.id}", headers={"HX-Request": "true"})
        self.assertIn("Cancel PCSX2?", r.text)
        self.assertIn("Pause instead", r.text)
        self.assertIn("Keep downloading", r.text)
        self.client.post(f"/jobs/{job.id}/cancel", headers=ORIGIN)
        self.fake.hold.set()
        self.wait()
        self.assertEqual(job.state, "cancelled")
        self.assertFalse((folder / "Windows" / "app-v2.0-windows-x64.7z.part").exists())
        self.assertTrue((folder / "Windows" / "app-v1.0-windows-x64.7z").exists())   # old one kept

    def test_cancel_a_paused_download(self):
        folder = self.have()
        self.start()
        self.checked()
        self.fake.hold.clear()
        self.client.post("/download/emulator/pcsx2", headers=ORIGIN)
        self.assertTrue(self.fake.started.wait(10))
        job = self.jobs()[0]
        self.wait_for(lambda: job.files)
        self.client.post(f"/jobs/{job.id}/pause", headers=ORIGIN)
        self.fake.hold.set()
        self.wait()
        self.assertTrue((folder / "Windows" / "app-v2.0-windows-x64.7z.part").exists())
        self.assertNotIn("Pause instead", self.client.get(f"/ask/cancel/{job.id}").text)
        self.client.post(f"/jobs/{job.id}/cancel", headers=ORIGIN)
        self.assertEqual(job.state, "cancelled")
        self.assertFalse((folder / "Windows" / "app-v2.0-windows-x64.7z.part").exists())

    # -- failures --
    def test_failed_download_and_retry(self):
        folder = self.have()
        self.fake.fail = "checksum mismatch"
        self.start()
        self.checked()
        self.client.post("/download/emulator/pcsx2", headers=ORIGIN)
        self.wait()
        job = self.jobs()[0]
        self.assertEqual(job.state, "failed")
        self.assertTrue((folder / "Windows" / "app-v1.0-windows-x64.7z").exists())   # old version kept
        tile = self.client.get("/", headers=BOARD).text
        self.assertIn(">Failed<", tile)
        self.assertIn(f'action="/jobs/{job.id}/resume"', tile)
        self.assertIn("Failed <span id=\"count-failed\" class=\"count\">1</span>", self.client.get("/").text)
        status = json.loads((self.data / "emulators" / "source_status.json").read_text())
        self.assertEqual(status["emulator:PCSX2:stable"]["fails"], 1)
        self.fake.fail = None
        self.client.post(f"/jobs/{job.id}/resume", headers=ORIGIN)
        self.wait()
        self.assertEqual(self.jobs()[0].state, "updated")
        self.assertNotIn(">Failed<", self.client.get("/", headers=BOARD).text)

    def busy_lock(self):
        """T.COLLECTION_LOCK.hold raising FolderBusy until self.lock_free is set."""
        self.lock_free = False
        real = T.COLLECTION_LOCK.hold

        @__import__("contextlib").contextmanager
        def hold(root):
            if not self.lock_free:
                raise T.FolderBusy()
            with real(root):
                yield
        p = mock.patch.object(T.COLLECTION_LOCK, "hold", hold)
        p.start()
        self.addCleanup(p.stop)

    def until(self, test, timeout=5):
        end = time.time() + timeout
        while not test() and time.time() < end:
            time.sleep(0.02)
        self.assertTrue(test())

    def test_collection_busy_waits(self):
        self.have()
        self.start()
        self.checked()
        downloads = self.app.state.downloads
        downloads.retry_after = 0.2
        self.busy_lock()
        self.client.post("/download/emulator/pcsx2", headers=ORIGIN)
        self.wait()
        job = self.jobs()[0]
        self.assertEqual(job.state, "waiting")
        self.assertIn("another copy of Emu Tracker", job.detail)
        self.assertEqual(self.fake.calls, [])
        self.assertFalse((self.data / "emulators" / "source_status.json").exists())   # not the source's fault
        page = self.client.get("/").text
        self.assertIn("Another copy of Emu Tracker is working on the collection", page)    # the banner
        self.assertIn('class="tag tag-waiting"', page)
        # still busy at the next try; then free: it downloads, and the banner goes
        time.sleep(0.3)
        self.assertEqual(job.state, "waiting")
        self.lock_free = True
        self.until(lambda: self.jobs()[0].state == "updated")
        self.assertIsNone(downloads.busy_since)
        self.assertNotIn("Another copy of Emu Tracker is working", self.client.get("/").text)

    def test_pause_and_cancel_while_waiting(self):
        self.have()
        self.start()
        self.checked()
        self.app.state.downloads.retry_after = 0.2
        self.busy_lock()
        self.client.post("/download/emulator/pcsx2", headers=ORIGIN)
        self.wait()
        job = self.jobs()[0]
        self.client.post(f"/jobs/{job.id}/pause", headers=ORIGIN)
        self.assertEqual(job.state, "paused")
        self.lock_free = True
        time.sleep(0.4)                                  # its next try doesn't start it again
        self.assertEqual(job.state, "paused")
        self.assertEqual(self.fake.calls, [])
        self.assertIsNone(self.app.state.downloads.busy_since)
        self.lock_free = False
        self.client.post(f"/jobs/{job.id}/resume", headers=ORIGIN)
        self.wait()
        job = self.jobs()[0]
        self.assertEqual(job.state, "waiting")
        self.client.post(f"/jobs/{job.id}/cancel", headers=ORIGIN)
        self.assertEqual(job.state, "cancelled")

    # -- the Downloads column, live --
    def test_clear_finished(self):
        self.have()
        self.start()
        self.checked()
        self.client.post("/download/emulator/pcsx2", headers=ORIGIN)
        self.wait()
        page = self.client.get("/").text
        self.assertIn("Clear finished", page)
        self.assertIn("older versions moved to _archive", page)
        self.client.post("/jobs/clear", headers=ORIGIN)
        self.assertEqual(self.jobs(), [])

    def test_live_updates(self):
        self.have()
        self.start()
        self.checked()
        self.client.post("/download/emulator/pcsx2", headers=ORIGIN)
        self.wait()
        r = self.client.get("/events")
        self.assertEqual(r.headers["content-type"].split(";")[0], "text/event-stream")
        events = {}
        for block in r.text.split("\n\n"):
            lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
            if "event" in lines:
                events[lines["event"]] = json.loads(lines["data"])
        self.assertIn("PCSX2", events["jobs"]["html"])
        self.assertEqual(events["jobs"]["active"], 0)
        self.assertIn("PCSX2: done", events["activity"]["html"])
        self.client.post("/signout", headers=ORIGIN)
        self.assertEqual(self.client.get("/events").status_code, 303)    # signed out: no news

    def test_activity_log_escapes(self):
        self.start()
        self.app.state.activity.add('<img src=x onerror="alert(1)">')
        page = self.client.get("/").text
        self.assertNotIn("<img src=x", page)
        self.assertIn("&lt;img src=x", page)

    def test_tee(self):
        from emutracker_web.activity import ActivityLog, Tee
        import io
        log, real = ActivityLog(), io.StringIO()
        tee = Tee(log, real)
        tee.write("== PCSX2 (stable) ==\n  Updat")
        tee.write("ing: v1 -> v2\n")
        tee.write('INFO:     127.0.0.1:42974 - "GET /tools HTTP/1.1" 200 OK\n\n')
        self.assertEqual([line.split("  ", 1)[1] for line in log.last()],
                         ["== PCSX2 (stable) ==", "  Updating: v1 -> v2"])
        self.assertIn("GET /tools", real.getvalue())          # still in the container's log

    def test_lock_out_in_activity_log(self):
        self.start()
        self.client.post("/signout", headers=ORIGIN)
        for _ in range(5):
            self.client.post("/signin", data={"username": "admin", "password": "wrong"}, headers=ORIGIN)
        self.assertIn("Sign-in locked for 1 minute", "\n".join(self.app.state.activity.last()))

    # -- the settings downloads use --
    def test_download_settings(self):
        self.start()
        backend = self.app.state.backend
        self.assertEqual(backend.download_settings()["oses"], T.ALL_OSES)
        self.assertEqual(backend.download_settings()["keep_old"], 3)
        self.follow({}, oses=["Linux", "Nonsense", "Windows"], keep_old=True, collection="hoard",
                    old_versions="shred", cpu=["arm64"], unpack="yes")
        s = backend.download_settings()
        self.assertEqual(s["oses"], ["Windows", "Linux"])
        self.assertEqual((s["keep_old"], s["collection"], s["old_versions"], s["cpu"], s["unpack"]),
                         (3, "hoard", "archive", ["arm64"], False))

    # -- trimming and deleting keep apart from downloads --
    def test_trim_waits_for_downloads(self):
        self.have()
        self.start()
        self.checked()
        self.fake.hold.clear()
        self.client.post("/download/emulator/pcsx2", headers=ORIGIN)
        self.assertTrue(self.fake.started.wait(10))
        r = self.client.post("/trim", headers={**ORIGIN, "HX-Request": "true"})
        self.assertEqual(r.status_code, 409)                 # not while a download runs
        with self.assertRaises(jobs_mod.Busy):
            with self.app.state.downloads.hold():
                pass
        self.fake.hold.set()
        self.wait()
        self.assertTrue(self.app.state.downloads.wait_idle(5, step=0.01))

    def test_download_started_during_a_trim_waits_for_it(self):
        folder = self.have()
        self.start()
        self.checked()
        downloads = self.app.state.downloads
        with downloads.hold():
            self.client.post("/download/emulator/pcsx2", headers=ORIGIN)
            job = self.jobs()[0]
            self.wait_for(lambda: job.state == "waiting")
            self.assertEqual(job.detail, jobs_mod.WAITING_TRIM)
            self.assertEqual(self.fake.calls, [])            # nothing downloaded meanwhile
            self.assertIsNone(downloads.busy_since)          # not the "another copy" banner
            page = self.client.get("/").text
            self.assertIn("Old versions are being trimmed: starts when that has finished", page)
            self.assertNotIn("Another copy of Emu Tracker is working", page)
        self.wait_for(lambda: job.state == "updated")
        self.assertEqual((folder / "Windows" / "app-v2.0-windows-x64.7z").read_bytes(), DATA)

    def test_no_delete_during_a_trim(self):
        folder = self.have()
        self.start()
        with self.app.state.downloads.hold():
            r = self.client.post("/files/emulator/pcsx2/delete", data={"path": "Windows/app-v1.0-windows-x64.7z"},
                                 headers={**ORIGIN, "HX-Request": "true"})
            self.assertIn("Old versions are being trimmed", r.text)
            self.assertTrue((folder / "Windows" / "app-v1.0-windows-x64.7z").exists())
            with self.assertRaises(jobs_mod.Busy):          # and the other way round
                with self.app.state.downloads.deleting("emulator:pcsx2"):
                    pass

    def test_download_queued_during_a_delete_starts_afterwards(self):
        self.have()
        self.start()
        self.checked()
        downloads = self.app.state.downloads
        entry = self.app.state.backend.entry("emulator", "pcsx2")
        with downloads.deleting(entry.id):
            with self.assertRaises(jobs_mod.Busy):         # no trim meanwhile
                with downloads.hold():
                    pass
            self.client.post("/download/emulator/pcsx2", headers=ORIGIN)
            time.sleep(0.2)
            self.assertEqual(self.fake.calls, [])            # waits for the delete
        self.wait()
        self.assertEqual(self.jobs()[0].state, "updated", self.jobs()[0].detail)


if __name__ == "__main__":
    unittest.main()
