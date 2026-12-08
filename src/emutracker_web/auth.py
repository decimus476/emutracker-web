# SPDX-License-Identifier: GPL-3.0-or-later
"""Signing in: the password check, sessions kept on the server, and the wrong-password lock-out.

Sessions live in <config>/web/sessions.json (readable by the owner only), so a restart doesn't
sign anyone out and "Sign out on all devices" can clear them. The file holds a SHA-256 of each
session's secret, never the secret itself: someone who reads the file can't sign in with it.
"""

import hashlib
import hmac
import json
import secrets
import threading
from pathlib import Path

from .settings import write_safely

REMEMBER_SECONDS = 30 * 24 * 3600   # "Remember me": 30 days
SESSION_SECONDS = 24 * 3600         # without it: until the browser closes, at most a day

TRIES = 5                  # wrong passwords before a lock-out
FIRST_LOCK = 60            # the first lock-out: 1 minute
LATER_LOCK = 15 * 60       # each one after that: 15 minutes
FORGET_AFTER = 24 * 3600   # an address with no wrong tries for a day starts afresh


def password_ok(settings, user: str, password: str) -> bool:
    """Both compared in constant time, so the answer's timing gives nothing away."""
    user_ok = hmac.compare_digest(user.encode(), settings.user.encode())
    pw_ok = hmac.compare_digest(password.encode(), settings.password.encode())
    return user_ok and pw_ok


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class SessionStore:
    def __init__(self, path: Path, clock):
        self.path = path
        self.clock = clock
        self._lock = threading.Lock()
        self._sessions = self._load()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            sessions = data.get("sessions", {})
            return sessions if isinstance(sessions, dict) else {}
        except (OSError, ValueError, AttributeError):
            return {}   # missing or damaged: everyone signs in again, nothing worse

    def _save(self) -> None:
        now = self.clock()
        self._sessions = {k: v for k, v in self._sessions.items() if v.get("expires", 0) > now}
        write_safely(self.path, json.dumps({"sessions": self._sessions}, indent=1), mode=0o600)

    def create(self, user: str, remember: bool) -> str:
        """A new session; returns the secret for the cookie."""
        token = secrets.token_urlsafe(32)
        now = self.clock()
        with self._lock:
            self._sessions[_digest(token)] = {
                "user": user, "created": now, "remember": remember,
                "expires": now + (REMEMBER_SECONDS if remember else SESSION_SECONDS)}
            self._save()
        return token

    def user_for(self, token: str | None) -> str | None:
        if not token:
            return None
        with self._lock:
            s = self._sessions.get(_digest(token))
        if not s or s.get("expires", 0) <= self.clock():
            return None
        return s.get("user")

    def end(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            if self._sessions.pop(_digest(token), None) is not None:
                self._save()

    def end_all(self) -> int:
        with self._lock:
            n = len(self._sessions)
            self._sessions = {}
            self._save()
        return n


class LockOut:
    """Wrong-password counting per address (kept in memory: a restart clears it)."""

    def __init__(self, clock):
        self.clock = clock
        self._lock = threading.Lock()
        self._by_addr: dict[str, dict] = {}

    def wait_for(self, addr: str) -> int:
        """Seconds this address must still wait (0 = it may try)."""
        with self._lock:
            rec = self._by_addr.get(addr)
            if not rec:
                return 0
            left = rec["until"] - self.clock()
            return max(0, int(left + 0.999))

    def failed(self, addr: str) -> int:
        """Count a wrong try. Returns the length of a lock-out it started (0 = none)."""
        now = self.clock()
        with self._lock:
            rec = self._by_addr.get(addr)
            if rec is None or now - rec["last"] > FORGET_AFTER:
                rec = {"fails": 0, "locks": 0, "until": 0.0, "last": now}
                self._by_addr[addr] = rec
            rec["fails"] += 1
            rec["last"] = now
            if rec["fails"] < TRIES:
                return 0
            length = FIRST_LOCK if rec["locks"] == 0 else LATER_LOCK
            rec.update(fails=0, locks=rec["locks"] + 1, until=now + length)
            return length

    def succeeded(self, addr: str) -> None:
        with self._lock:
            self._by_addr.pop(addr, None)
