# SPDX-License-Identifier: GPL-3.0-or-later
"""Sign-in, sessions, the lock-out, the origin check and the security headers."""

import _env  # noqa: F401  (first: paths and throwaway folders)

import dataclasses
import json
import os
import re
import stat
import unittest

from fastapi.testclient import TestClient

from emutracker_web import __version__, auth
from emutracker_web.app import COOKIE, create_app
from emutracker_web.settings import Settings, SettingsError, from_env

ORIGIN = {"Origin": "http://testserver"}


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def make(auth_on=True, base_url="http://testserver", trusted="127.0.0.1,::1"):
    folder = _env.temp_dir()
    settings = Settings(user="admin", password="secret" if auth_on else "", auth=auth_on,
                        trusted_proxies=trusted,
                        data_dir=folder / "data", config_dir=folder / "config")
    clock = Clock()
    app = create_app(settings, clock=clock)
    client = TestClient(app, base_url=base_url, follow_redirects=False)
    return client, app, clock, settings


def sign_in(client, password="secret", remember=False, headers=ORIGIN):
    data = {"username": "admin", "password": password}
    if remember:
        data["remember"] = "on"
    return client.post("/signin", data=data, headers=headers)


class SettingsTest(unittest.TestCase):
    def test_password_required(self):
        with self.assertRaises(SettingsError) as e:
            from_env({})
        self.assertIn("EMUTRACKER_WEB_PASSWORD", str(e.exception))

    def test_auth_off_needs_no_password(self):
        s = from_env({"EMUTRACKER_WEB_AUTH": "off"})
        self.assertFalse(s.auth)
        self.assertEqual(s.port, 8476)

    def test_values(self):
        s = from_env({"EMUTRACKER_WEB_PASSWORD": "pw", "EMUTRACKER_WEB_USER": "me",
                      "EMUTRACKER_WEB_PORT": "9000", "EMUTRACKER_CONFIG": "/c"})
        self.assertEqual((s.user, s.password, s.port, str(s.web_dir)), ("me", "pw", 9000, "/c/web"))

    def test_bad_port_and_auth(self):
        for env in ({"EMUTRACKER_WEB_PASSWORD": "pw", "EMUTRACKER_WEB_PORT": "x"},
                    {"EMUTRACKER_WEB_PASSWORD": "pw", "EMUTRACKER_WEB_PORT": "70000"},
                    {"EMUTRACKER_WEB_AUTH": "maybe"}):
            with self.assertRaises(SettingsError):
                from_env(env)

    def test_trusted_proxies(self):
        base = {"EMUTRACKER_WEB_PASSWORD": "pw"}
        self.assertEqual(from_env(base).trusted_proxies, "127.0.0.1,::1")
        s = from_env({**base, "EMUTRACKER_WEB_TRUSTED_PROXIES": " 172.18.0.5 , 10.0.0.0/8,fd00::/8"})
        self.assertEqual(s.trusted_proxies, "172.18.0.5,10.0.0.0/8,fd00::/8")
        with self.assertRaises(SettingsError) as e:
            from_env({**base, "EMUTRACKER_WEB_TRUSTED_PROXIES": "my-proxy"})
        self.assertIn("my-proxy", str(e.exception))
        with self.assertRaisesRegex(SettingsError, "isn't allowed"):
            from_env({**base, "EMUTRACKER_WEB_TRUSTED_PROXIES": "10.0.0.0/8, *"})

    def test_main_exits_2_without_password(self):
        from emutracker_web.__main__ import main
        self.assertEqual(main(), 2)   # _env removed every EMUTRACKER_WEB_ variable


class SignInTest(unittest.TestCase):
    def test_signed_out_goes_to_signin(self):
        client, *_ = make()
        for path in ("/", "/launchers", "/settings"):
            r = client.get(path)
            self.assertEqual(r.status_code, 303, path)
            self.assertEqual(r.headers["location"], "/signin")

    def test_htmx_request_signed_out(self):
        client, *_ = make()
        r = client.get("/", headers={"HX-Request": "true"})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.headers["hx-redirect"], "/signin")

    def test_open_paths(self):
        client, *_ = make()
        self.assertEqual(client.get("/signin").status_code, 200)
        r = client.get("/healthz")
        self.assertEqual(r.json(), {"status": "ok", "version": __version__})
        r = client.get("/static/js/htmx.min.js")
        self.assertEqual(r.status_code, 200)
        self.assertIn("htmx", r.text[:2000])

    def test_sign_in_and_out(self):
        client, app, *_ = make()
        r = sign_in(client)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "/")
        r = client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Signed in as", r.text)
        self.assertIn("EMU TRACKER", r.text)
        self.assertEqual(client.get("/signin").status_code, 303)   # already signed in
        r = client.post("/signout", headers=ORIGIN)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(client.get("/").status_code, 303)

    def test_old_cookie_useless_after_sign_out(self):
        client, *_ = make()
        sign_in(client)
        token = client.cookies.get(COOKIE)
        client.post("/signout", headers=ORIGIN)
        client.cookies.set(COOKIE, token)
        self.assertEqual(client.get("/").status_code, 303)

    def test_wrong_password(self):
        client, *_ = make()
        r = sign_in(client, password="nope")
        self.assertEqual(r.status_code, 401)
        self.assertIn("Wrong username or password", r.text)
        self.assertIsNone(client.cookies.get(COOKIE))
        r = client.post("/signin", data={"username": "root", "password": "secret"}, headers=ORIGIN)
        self.assertEqual(r.status_code, 401)

    def test_cookie_flags_session(self):
        client, *_ = make()
        cookie = sign_in(client).headers["set-cookie"]
        low = cookie.lower()
        self.assertIn("httponly", low)
        self.assertIn("samesite=lax", low)
        self.assertNotIn("max-age", low)    # without Remember me: gone when the browser closes
        self.assertNotIn("secure", low)     # plain HTTP: a Secure cookie would never come back

    def test_cookie_remember_me(self):
        client, *_ = make()
        cookie = sign_in(client, remember=True).headers["set-cookie"].lower()
        self.assertIn(f"max-age={30 * 24 * 3600}", cookie)

    def test_cookie_secure_on_https(self):
        client, *_ = make(base_url="https://testserver")
        cookie = sign_in(client, headers={"Origin": "https://testserver"}).headers["set-cookie"]
        self.assertIn("secure", cookie.lower())

    def test_cookie_secure_behind_https_proxy(self):
        client, *_ = make()
        cookie = sign_in(client, headers={**ORIGIN, "X-Forwarded-Proto": "https"}).headers["set-cookie"]
        self.assertIn("secure", cookie.lower())

    def test_auth_off(self):
        client, *_ = make(auth_on=False)
        r = client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("Sign out", r.text)


class SessionTest(unittest.TestCase):
    def test_sessions_survive_a_restart(self):
        client, app, clock, settings = make()
        sign_in(client)
        token = client.cookies.get(COOKIE)
        app2 = create_app(settings, clock=clock)
        client2 = TestClient(app2, follow_redirects=False)
        client2.cookies.set(COOKIE, token)
        self.assertEqual(client2.get("/").status_code, 200)

    def test_new_password_or_user_ends_every_session(self):
        client, app, clock, settings = make()
        sign_in(client)
        token = client.cookies.get(COOKIE)
        for changed in (dataclasses.replace(settings, password=settings.password + "-new"),
                        dataclasses.replace(settings, user="someone")):
            app2 = create_app(changed, clock=clock)
            client2 = TestClient(app2, follow_redirects=False)
            client2.cookies.set(COOKIE, token)
            self.assertEqual(client2.get("/").status_code, 303, changed)
            self.assertEqual(json.loads((settings.web_dir / "sessions.json").read_text())["sessions"], {})
        self.assertNotIn(settings.password, (settings.web_dir / "sessions.json").read_text())

    def test_file_is_private_and_holds_no_secret(self):
        client, app, clock, settings = make()
        sign_in(client)
        token = client.cookies.get(COOKIE)
        path = settings.web_dir / "sessions.json"
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        text = path.read_text()
        self.assertNotIn(token, text)
        self.assertEqual(len(json.loads(text)["sessions"]), 1)

    def test_expiry(self):
        client, app, clock, _ = make()
        sign_in(client)
        clock.now += auth.SESSION_SECONDS - 10
        self.assertEqual(client.get("/").status_code, 200)
        clock.now += 20
        self.assertEqual(client.get("/").status_code, 303)

    def test_remember_me_lasts_30_days(self):
        client, app, clock, _ = make()
        sign_in(client, remember=True)
        clock.now += 29 * 24 * 3600
        self.assertEqual(client.get("/").status_code, 200)
        clock.now += 2 * 24 * 3600
        self.assertEqual(client.get("/").status_code, 303)

    def test_end_all(self):
        client, app, *_ = make()
        sign_in(client)
        self.assertEqual(app.state.sessions.end_all(), 1)
        self.assertEqual(client.get("/").status_code, 303)

    def test_damaged_file(self):
        _, _, clock, settings = make()
        settings.web_dir.mkdir(parents=True)
        (settings.web_dir / "sessions.json").write_text("{not json")
        client = TestClient(create_app(settings, clock=clock), follow_redirects=False)
        self.assertEqual(sign_in(client).status_code, 303)


class LockOutTest(unittest.TestCase):
    def test_five_wrong_tries_then_a_minute(self):
        client, app, clock, _ = make()
        with self.assertLogs("emutracker_web", "WARNING") as logs:
            for _ in range(4):
                self.assertEqual(sign_in(client, password="x").status_code, 401)
            r = sign_in(client, password="x")
        self.assertEqual(r.status_code, 429)
        self.assertIn("1 minute", r.text)
        self.assertIn("locked", logs.output[0])
        # even the right password waits
        r = sign_in(client)
        self.assertEqual(r.status_code, 429)
        self.assertIsNone(client.cookies.get(COOKIE))
        clock.now += 61
        self.assertEqual(sign_in(client).status_code, 303)

    def test_keeps_failing_then_15_minutes(self):
        client, app, clock, _ = make()
        with self.assertLogs("emutracker_web", "WARNING"):
            for _ in range(5):
                sign_in(client, password="x")
            clock.now += 61
            for _ in range(4):
                self.assertEqual(sign_in(client, password="x").status_code, 401)
            r = sign_in(client, password="x")
        self.assertIn("15 minutes", r.text)
        clock.now += 14 * 60
        self.assertEqual(sign_in(client).status_code, 429)
        clock.now += 61
        self.assertEqual(sign_in(client).status_code, 303)

    def guess(self, client, visitor, password="x"):
        return sign_in(client, password=password, headers={**ORIGIN, "X-Forwarded-For": visitor})

    def test_behind_a_trusted_proxy_each_visitor_counts_alone(self):
        # the test client connects as "testclient": here it plays the reverse proxy
        client, *_ = make(trusted="testclient")
        with self.assertLogs("emutracker_web", "WARNING") as logs:
            for _ in range(5):
                self.guess(client, "203.0.113.7")
        self.assertIn("203.0.113.7", logs.output[0])
        self.assertEqual(self.guess(client, "203.0.113.7", "secret").status_code, 429)
        self.assertEqual(self.guess(client, "192.168.1.20", "secret").status_code, 303)  # the owner

    def test_untrusted_forwarded_for_is_ignored(self):
        # without trusting the sender, a made-up X-Forwarded-For on each try doesn't dodge the count
        client, *_ = make()
        with self.assertLogs("emutracker_web", "WARNING"):
            for n in range(5):
                self.guess(client, f"198.51.100.{n}")
        self.assertEqual(self.guess(client, "198.51.100.99", "secret").status_code, 429)

    def test_success_clears_the_count(self):
        lock = auth.LockOut(Clock())
        for _ in range(4):
            lock.failed("1.2.3.4")
        lock.succeeded("1.2.3.4")
        for _ in range(4):
            self.assertEqual(lock.failed("1.2.3.4"), 0)

    def test_per_address(self):
        lock = auth.LockOut(Clock())
        for _ in range(5):
            lock.failed("1.2.3.4")
        self.assertGreater(lock.wait_for("1.2.3.4"), 0)
        self.assertEqual(lock.wait_for("5.6.7.8"), 0)


class OriginTest(unittest.TestCase):
    def test_post_without_origin_refused(self):
        client, *_ = make()
        r = sign_in(client, headers={})
        self.assertEqual(r.status_code, 403)

    def test_post_from_another_site_refused(self):
        client, *_ = make()
        sign_in(client)
        for headers in ({"Origin": "http://evil.example"}, {"Origin": "null"},
                        {"Referer": "http://evil.example/page"}):
            r = client.post("/signout", headers=headers)
            self.assertEqual(r.status_code, 403, headers)
        self.assertEqual(client.get("/").status_code, 200)   # still signed in

    def test_referer_from_this_site_accepted(self):
        client, *_ = make()
        r = sign_in(client, headers={"Referer": "http://testserver/signin"})
        self.assertEqual(r.status_code, 303)

    def test_forwarded_host(self):
        client, *_ = make()
        r = sign_in(client, headers={"Origin": "https://emu.example.lan",
                                     "X-Forwarded-Host": "emu.example.lan"})
        self.assertEqual(r.status_code, 303)


class HeadersTest(unittest.TestCase):
    def test_security_headers_everywhere(self):
        client, *_ = make()
        for path in ("/signin", "/healthz", "/", "/static/css/app.css"):
            r = client.get(path)
            csp = r.headers.get("content-security-policy", "")
            self.assertIn("default-src 'self'", csp, path)
            self.assertIn("frame-ancestors 'none'", csp, path)
            self.assertEqual(r.headers.get("x-content-type-options"), "nosniff", path)
            self.assertEqual(r.headers.get("x-frame-options"), "DENY", path)

    def test_pages_not_cached(self):
        client, *_ = make()
        self.assertEqual(client.get("/signin").headers.get("cache-control"), "no-store")

    def test_nothing_loaded_from_other_sites(self):
        client, *_ = make()
        pages = [client.get("/signin").text]
        sign_in(client)
        pages.append(client.get("/").text)
        for text in pages:
            links = re.findall(r'(?:src|href)="([^"]*)"', text)
            self.assertTrue(links)
            for link in links:
                self.assertTrue(link.startswith("/") and not link.startswith("//"), link)

    def test_theme_cookie(self):
        client, *_ = make()
        self.assertIn('class="theme-auto"', client.get("/signin").text)
        client.cookies.set("et_theme", "dark")
        self.assertIn('class="theme-dark"', client.get("/signin").text)
        client.cookies.set("et_theme", "<script>")
        self.assertIn('class="theme-auto"', client.get("/signin").text)


class WriteSafelyTest(unittest.TestCase):
    def test_replaces_and_leaves_no_temp_files(self):
        from emutracker_web.settings import write_safely
        folder = _env.temp_dir()
        target = folder / "sub" / "x.json"
        write_safely(target, "one")
        write_safely(target, "two", mode=0o600)
        self.assertEqual(target.read_text(), "two")
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o600)
        self.assertEqual([p.name for p in target.parent.iterdir()], ["x.json"])


if __name__ == "__main__":
    unittest.main()
