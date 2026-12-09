# SPDX-License-Identifier: GPL-3.0-or-later
"""Imported first by every test module: the source on the path, and throwaway folders so a test
never touches real settings or a real collection."""

import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

# Emu Tracker's backend (later build steps): EMUTRACKER_CORE_SRC, else a checkout beside this one.
_core = os.environ.get("EMUTRACKER_CORE_SRC") or str(REPO.parent / "emutracker" / "src")
if Path(_core, "emutracker").is_dir():
    sys.path.insert(1, str(Path(_core).resolve()))

_TMP = tempfile.mkdtemp(prefix="emutracker-web-tests-")
for _name in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "HOME"):
    os.environ[_name] = os.path.join(_TMP, _name.lower())
for _name in list(os.environ):
    if _name.startswith("EMUTRACKER_WEB_"):
        del os.environ[_name]

from emutracker_web import auth as _auth  # noqa: E402  (after the paths above)

_auth.HASH_ROUNDS = 1000                   # the slow sign-in hash would slow every test app


def temp_dir() -> Path:
    """A fresh empty folder inside this run's throwaway folder."""
    return Path(tempfile.mkdtemp(dir=_TMP))
