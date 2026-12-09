# SPDX-License-Identifier: GPL-3.0-or-later
"""The container's settings (environment variables) and safe file writing.

EMUTRACKER_WEB_USER      sign-in name (default admin)
EMUTRACKER_WEB_PASSWORD  sign-in password; required unless EMUTRACKER_WEB_AUTH=off
EMUTRACKER_WEB_AUTH      on (default) / off: off = no sign-in (only behind something that has one)
EMUTRACKER_WEB_PORT      port to listen on (default 8476)
EMUTRACKER_WEB_TRUSTED_PROXIES
                         your reverse proxy's address(es), comma separated (172.18.0.5, or a
                         range like 172.18.0.0/16): only connections from these may say who the
                         real visitor is (X-Forwarded-For). Default: this container only.
EMUTRACKER_DATA          the collection (default /data)
EMUTRACKER_CONFIG        settings, token and cache (default /config); the web UI's own files
                         go in its web/ folder
"""

import ipaddress
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PORT = 8476


class SettingsError(Exception):
    """A setting is missing or wrong; the message says what to do."""


@dataclass(frozen=True)
class Settings:
    user: str = "admin"
    password: str = ""
    auth: bool = True
    port: int = DEFAULT_PORT
    trusted_proxies: str = "127.0.0.1,::1"
    data_dir: Path = Path("/data")
    config_dir: Path = Path("/config")

    @property
    def web_dir(self) -> Path:
        """The web UI's own files (sessions, webui.json) inside the config folder."""
        return self.config_dir / "web"


def from_env(env=None) -> Settings:
    env = os.environ if env is None else env
    auth_text = env.get("EMUTRACKER_WEB_AUTH", "on").strip().lower()
    if auth_text not in ("on", "off", "true", "false", "yes", "no", "1", "0"):
        raise SettingsError(f"EMUTRACKER_WEB_AUTH must be on or off, not {auth_text!r}.")
    auth = auth_text in ("on", "true", "yes", "1")
    user = env.get("EMUTRACKER_WEB_USER", "").strip() or "admin"
    password = env.get("EMUTRACKER_WEB_PASSWORD", "")
    if auth and not password:
        raise SettingsError(
            "no password set. Set EMUTRACKER_WEB_PASSWORD in the container's settings "
            "(or EMUTRACKER_WEB_AUTH=off to turn sign-in off, only if something in front of "
            "it already asks for one).")
    port_text = env.get("EMUTRACKER_WEB_PORT", "").strip() or str(DEFAULT_PORT)
    try:
        port = int(port_text)
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise SettingsError(f"EMUTRACKER_WEB_PORT must be a port number, not {port_text!r}.")
    proxies = ",".join(p.strip() for p in env.get("EMUTRACKER_WEB_TRUSTED_PROXIES", "").split(",") if p.strip())
    for p in proxies.split(",") if proxies else []:
        if p == "*":                 # every visitor could then choose the address they seem to have
            raise SettingsError("EMUTRACKER_WEB_TRUSTED_PROXIES: * isn't allowed: it would let anyone "
                                "get past the sign-in lock-out. Give the proxy's address or a range "
                                "like 172.18.0.0/16.")
        try:
            ipaddress.ip_network(p, strict=False)
        except ValueError:
            raise SettingsError(f"EMUTRACKER_WEB_TRUSTED_PROXIES: {p!r} isn't an address or a range "
                                f"like 172.18.0.0/16.") from None
    return Settings(user=user, password=password if auth else "", auth=auth, port=port,
                    trusted_proxies=proxies or "127.0.0.1,::1",
                    data_dir=Path(env.get("EMUTRACKER_DATA") or "/data"),
                    config_dir=Path(env.get("EMUTRACKER_CONFIG") or "/config"))


def write_safely(path: Path, text: str, mode: int = 0o644) -> None:
    """Write a file through a temporary file swapped in, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
