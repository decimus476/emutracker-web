# SPDX-License-Identifier: GPL-3.0-or-later
"""The image's Dockerfile (the image itself is built and tried in CI)."""

import _env  # noqa: F401  (first: paths and throwaway folders)

import re
import unittest
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parent.parent / "docker" / "Dockerfile"


class ImageTest(unittest.TestCase):
    def test_not_started_in_emutracker_app_folder(self):
        # Emu Tracker's image works in /app, beside its launch file emutracker.py; started
        # there, `import emutracker` finds that file instead of the package and the web UI
        # stops at once (CI, 2026-12-08).
        workdirs = re.findall(r"^WORKDIR\s+(\S+)", DOCKERFILE.read_text(), re.M)
        self.assertTrue(workdirs, "the Dockerfile must set its own WORKDIR")
        self.assertNotEqual(workdirs[-1].rstrip("/"), "/app")


if __name__ == "__main__":
    unittest.main()
