# SPDX-License-Identifier: GPL-3.0-or-later
"""The web app: `create_app(settings)` builds it (the tests build it with their own settings
and clock).

Every request passes three checks, in this order:
  1. a change (POST and the like) must come from this site's own pages (Origin / Referer);
  2. without a session only the sign-in page, /healthz and /static are reachable;
  3. every answer gets the security headers (a strict Content-Security-Policy and friends).
"""

import logging
import time
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from . import __version__
from .auth import REMEMBER_SECONDS, TRIES, LockOut, SessionStore, password_ok

HERE = Path(__file__).resolve().parent
COOKIE = "et_session"
THEME_COOKIE = "et_theme"
THEMES = ("light", "dark", "auto")
OPEN_PATHS = ("/signin", "/healthz")
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")

CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
       "connect-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
       "form-action 'self'; object-src 'none'")
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}

# The tabs in the top bar; pages not built yet show a note saying so.
TABS = [("/", "Emulators", 2), ("/launchers", "Launchers", 2), ("/tools", "Tools", 2),
        ("/follow", "Follow", 4), ("/settings", "Settings", 6)]

log = logging.getLogger("emutracker_web")


def is_https(request: Request) -> bool:
    """HTTPS here or at the reverse proxy in front (which says so in X-Forwarded-Proto)."""
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"


def same_origin(request: Request) -> bool:
    """A change must come from one of this site's pages: the browser's Origin (or, failing
    that, Referer) must name the address the page was reached at. Pages on other sites can
    make a browser send a form here, but can't fake these headers."""
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source or source == "null":
        return False
    host = urlsplit(source).netloc.lower()
    allowed = {request.headers.get("host", "").lower()}
    # A reverse proxy may pass the address it was reached at here instead of in Host.
    for fwd in request.headers.get("x-forwarded-host", "").split(","):
        if fwd.strip():
            allowed.add(fwd.strip().lower())
    return bool(host) and host in allowed


def client_addr(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def create_app(settings, clock=time.time) -> FastAPI:
    app = FastAPI(title="Emu Tracker", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None)
    sessions = SessionStore(settings.web_dir / "sessions.json", clock)
    lockout = LockOut(clock)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    app.state.settings = settings
    app.state.sessions = sessions
    app.state.lockout = lockout

    def current_user(request: Request) -> str | None:
        if not settings.auth:
            return settings.user
        return sessions.user_for(request.cookies.get(COOKIE))

    def theme_of(request: Request) -> str:
        theme = request.cookies.get(THEME_COOKIE, "auto")
        return theme if theme in THEMES else "auto"

    def page(request: Request, name: str, status: int = 200, **context) -> Response:
        context.setdefault("user", current_user(request))
        context.update(theme=theme_of(request), version=__version__, auth=settings.auth,
                       tabs=TABS)
        return templates.TemplateResponse(request, name, context, status_code=status)

    @app.middleware("http")
    async def checks(request: Request, call_next):
        path = request.url.path
        if request.method not in SAFE_METHODS and not same_origin(request):
            response = PlainTextResponse(
                "This change didn't come from Emu Tracker's own page, so it was refused.",
                status_code=403)
        elif (settings.auth and not path.startswith("/static/") and path not in OPEN_PATHS
              and current_user(request) is None):
            if request.headers.get("hx-request"):
                # htmx follows this header with a full page load
                response = Response(status_code=401, headers={"HX-Redirect": "/signin"})
            elif request.method in SAFE_METHODS:
                response = RedirectResponse("/signin", status_code=303)
            else:
                response = PlainTextResponse("Please sign in again.", status_code=401)
        else:
            response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        if not path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.get("/healthz")
    def healthz():
        return JSONResponse({"status": "ok", "version": __version__})

    @app.get("/signin")
    def signin_page(request: Request):
        if not settings.auth or current_user(request):
            return RedirectResponse("/", status_code=303)
        return page(request, "signin.html", username="")

    @app.post("/signin")
    def signin(request: Request, username: str = Form(""), password: str = Form(""),
               remember: str = Form("")):
        if not settings.auth:
            return RedirectResponse("/", status_code=303)
        addr = client_addr(request)
        wait = lockout.wait_for(addr)
        if wait:
            return page(request, "signin.html", status=429, username=username,
                        error=f"Too many wrong tries. Try again in {_duration(wait)}.")
        if not password_ok(settings, username, password):
            locked = lockout.failed(addr)
            if locked:
                log.warning("Sign-in locked for %s after %d wrong tries from %s",
                            _duration(locked), TRIES, addr)
                return page(request, "signin.html", status=429, username=username,
                            error=f"Too many wrong tries. Try again in {_duration(locked)}.")
            return page(request, "signin.html", status=401, username=username,
                        error="Wrong username or password.")
        lockout.succeeded(addr)
        remember_me = remember in ("on", "1", "true", "yes")
        token = sessions.create(settings.user, remember_me)
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(COOKIE, token, httponly=True, samesite="lax", path="/",
                            secure=is_https(request),
                            max_age=REMEMBER_SECONDS if remember_me else None)
        return response

    @app.post("/signout")
    def signout(request: Request):
        sessions.end(request.cookies.get(COOKIE))
        response = RedirectResponse("/signin", status_code=303)
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax",
                               secure=is_https(request))
        return response

    def placeholder(request: Request, title: str, step: int):
        return page(request, "home.html", title=title, step=step, active=request.url.path)

    def tab_route(title: str, step: int):
        def route(request: Request):
            return placeholder(request, title, step)
        return route

    for href, title, step in TABS:
        app.add_api_route(href, tab_route(title, step), methods=["GET"],
                          name=f"tab_{title.lower()}")

    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    # Outermost: behind a trusted reverse proxy, the real visitor's address (X-Forwarded-For)
    # replaces the proxy's, so the wrong-password count is per visitor, not one for everyone.
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=settings.trusted_proxies)
    return app


def _duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    minutes = (seconds + 59) // 60
    return f"{minutes} minute{'s' if minutes != 1 else ''}"
