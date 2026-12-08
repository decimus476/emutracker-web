# SPDX-License-Identifier: GPL-3.0-or-later
"""`python3 -m emutracker_web`: check the settings, then serve the page with Uvicorn."""

import sys

from . import __version__
from .settings import SettingsError, from_env


def main() -> int:
    try:
        settings = from_env()
    except SettingsError as e:
        print(f"emutracker-web: {e}", file=sys.stderr)
        return 2
    import uvicorn
    from emutracker import tracker as T

    from .app import create_app

    T.prefer_ipv4()          # as Emu Tracker does: a broken IPv6 route would stall every check
    print(f"emutracker-web {__version__} on port {settings.port}", flush=True)
    uvicorn.run(create_app(settings, background=True), host="0.0.0.0", port=settings.port,
                proxy_headers=False,   # the app does it (create_app), with the trusted proxies
                server_header=False, log_level="info",
                timeout_graceful_shutdown=3)   # the live updates (/events) never end by themselves
    return 0


if __name__ == "__main__":
    sys.exit(main())
