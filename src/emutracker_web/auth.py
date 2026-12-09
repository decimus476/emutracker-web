# SPDX-License-Identifier: GPL-3.0-or-later
"""Signing in: the password check, sessions kept on the server, and the wrong-password lock-out.

Sessions live in <config>/web/sessions.json (readable by the owner only), so a restart doesn't
sign anyone out and "Sign out on all devices" can clear them. The file holds a SHA-256 of each
session's secret, never the secret itself: someone who reads the file can't sign in with it.
It also keeps a slow, salted hash of the user name and password the sessions were made with:
when either changes (a new EMUTRACKER_WEB_PASSWORD, then a restart), every session ends.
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
HASH_ROUNDS = 200_000      # the sign-in hash in sessions.json: slow to guess from (tests lower it)


def password_ok(settings, user: str, password: str) -> bool:
    """Both compared in constant time, so the answer's timing gives nothing away."""
    user_ok = hmac.compare_digest(user.encode(), settings.user.encode())
    pw_ok = hmac.compare_digest(password.encode(), settings.password.encode())
    return user_ok and pw_ok


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _sign_in_hash(user: str, password: str, salt: str) -> str:
    """Who may sign in, as a hash nobody can easily turn back into the password."""
    return hashlib.pbkdf2_hmac("sha256", f"{user}\0{password}".encode(), bytes.fromhex(salt),
                               HASH_ROUNDS).hex()


class SessionStore:
    def __init__(self, path: Path, clock, user: str = "", password: str = ""):
        self.path = path
        self.clock = clock
        self._lock = threading.Lock()
        self._salt, self._made_for = "", ""
        self._sessions = self._load()
        if password:                 # with sign-in on: the sessions were made for these?
            if not self._salt or not hmac.compare_digest(
                    _sign_in_hash(user, password, self._salt), self._made_for):
                had = bool(self._sessions)
                self._salt = secrets.token_hex(16)
                self._made_for = _sign_in_hash(user, password, self._salt)
                self._sessions = {}
                if had or self.path.exists():
                    self._save()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            sessions = data.get("sessions", {})
            made = data.get("made_for") or {}
            self._salt, self._made_for = str(made.get("salt", "")), str(made.get("hash", ""))
            return sessions if isinstance(sessions, dict) else {}
        except (OSError, ValueError, AttributeError):
            return {}   # missing or damaged: everyone signs in again, nothing worse

    def _save(self) -> None:
        now = self.clock()
        self._sessions = {k: v for k, v in self._sessions.items() if v.get("expires", 0) > now}
        data = {"sessions": self._sessions}
        if self._salt:
            data["made_for"] = {"salt": self._salt, "hash": self._made_for}
        write_safely(self.path, json.dumps(data, indent=1), mode=0o600)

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
