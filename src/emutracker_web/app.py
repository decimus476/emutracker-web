# SPDX-License-Identifier: GPL-3.0-or-later
"""The web app: `create_app(settings)` builds it (the tests build it with their own settings
and clock).

Every request passes three checks, in this order:
  1. a change (POST and the like) must come from this site's own pages (Origin / Referer);
  2. without a session only the sign-in page, /healthz and /static are reachable;
  3. every answer gets the security headers (a strict Content-Security-Policy and friends).
"""

import logging
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Form, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from emutracker import tracker as T
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from . import __version__, dashboard, notes
from .auth import REMEMBER_SECONDS, TRIES, LockOut, SessionStore, password_ok
from .backend import KINDS, Backend, channels_of
from .icons import Icons
from .releases import Checker, ReleaseStore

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

# The tabs in the top bar: the three dashboards, then the pages not built yet, which show a
# note saying which build step brings them.
PLACEHOLDERS = [("/follow", "Follow", 4), ("/settings", "Settings", 6)]
TABS = [(href, title) for href, title in KINDS.values()] + [(h, t) for h, t, _ in PLACEHOLDERS]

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


def create_app(settings, clock=time.time, background=False) -> FastAPI:
    """background: start the work a real server does by itself (the daily online emulator
    list, release checks of what you follow, measuring the disk space). The tests leave it
    off and start what they need."""
    app = FastAPI(title="Emu Tracker", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None)
    sessions = SessionStore(settings.web_dir / "sessions.json", clock)
    lockout = LockOut(clock)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    backend = Backend(settings, clock)
    checker = Checker(ReleaseStore(settings.web_dir / "releases.json", clock),
                      settings.web_dir / "projects.json", clock)
    icons = Icons(settings.web_dir / "icons", clock)
    app.state.settings = settings
    app.state.sessions = sessions
    app.state.lockout = lockout
    app.state.backend, app.state.checker, app.state.icons = backend, checker, icons
    if background:
        threading.Thread(target=_start_up, args=(backend, checker), name="start-up",
                         daemon=True).start()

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

    for href, title, step in PLACEHOLDERS:
        app.add_api_route(href, tab_route(title, step), methods=["GET"],
                          name=f"tab_{title.lower()}")

    # -- the dashboards: Emulators, Launchers, Tools --
    def board_context(kind, query, filt):
        query = (query or "")[:100]
        b = dashboard.board(backend, checker, icons, kind, query, filt)
        if backend.usage is None and not backend.measuring:
            backend.measure()
        href, title = KINDS[kind]
        return dict(b=b, kind=kind, page_url=href, title=title, filters=dashboard.FILTERS,
                    strip=dashboard.status_strip(backend, checker, clock),
                    followed_any=bool(b.tiles) or bool(backend.followed()))

    def board_answer(request: Request, kind, query, filt):
        """The whole page, or (for htmx, which asks for #board) the board and the counts."""
        ctx = board_context(kind, query, filt)
        if wants_board(request):
            return templates.TemplateResponse(request, "_board.html", dict(ctx, oob=True))
        return page(request, "dashboard.html", active=ctx["page_url"], **ctx)

    def dashboard_route(kind: str):
        def route(request: Request, q: str = "", filter: str = "all"):
            return board_answer(request, kind, q, filter)
        return route

    for kind, (href, title) in KINDS.items():
        app.add_api_route(href, dashboard_route(kind), methods=["GET"], name=f"tab_{kind}s")

    def after_check(request: Request, kind, q, filt):
        kind = kind if kind in KINDS else "emulator"
        if wants_board(request):
            return board_answer(request, kind, q, filt)
        query = urlencode({k: v for k, v in (("q", q), ("filter", filt)) if v and v != "all"})
        return RedirectResponse(KINDS[kind][0] + ("?" + query if query else ""), status_code=303)

    @app.post("/check")
    def check_all(request: Request, kind: str = Form("emulator"), q: str = Form(""),
                  filter: str = Form("all")):
        """Check now: every entry you follow, whatever the last check's age."""
        backend.on_disk(fresh=True)
        for entry, channels in backend.followed_entries():
            for nightly in channels:
                checker.check(entry, nightly)
        backend.measure()
        log.info("Checking every followed entry for new releases")
        return after_check(request, kind, q, filter)

    @app.post("/check/{kind}/{key}")
    def check_one(request: Request, kind: str, key: str, q: str = Form(""),
                  filter: str = Form("all")):
        entry = backend.entry(kind, key)
        if entry is None:
            return PlainTextResponse("No such entry.", status_code=404)
        for nightly in followed_channels(entry):
            checker.check(entry, nightly)
        return after_check(request, kind, q, filter)

    def followed_channels(entry):
        return channels_of(entry, backend.followed().get(entry.id, "stable"))

    # -- release notes --
    @app.get("/notes/{kind}/{key}")
    def release_notes(request: Request, kind: str, key: str):
        entry = backend.entry(kind, key)
        if entry is None:
            return PlainTextResponse("No such entry.", status_code=404)
        channels = followed_channels(entry)
        sections = []
        for nightly in channels:
            cached = checker.store.get(entry.id, nightly)
            if cached is None:
                checker.check(entry, nightly)
            rel = cached["rel"] if cached else None
            page_url = (rel.url if rel and rel.url else "") or T.release_page(entry.cfg)
            sections.append({
                "label": entry.nightly_label.capitalize() if nightly else "Stable",
                "rel": rel, "error": cached["error"] if cached and not rel else "",
                "html": notes.render(rel.notes) if rel and rel.notes else "",
                "release_page": page_url,
                "release_text": rel.version if rel and rel.url else _short_url(page_url)})
        project = T.project_page(entry.cfg)
        for s in sections:                       # don't link the same page twice
            if s["release_page"] == project:
                s["release_page"] = ""
        ctx = dict(entry=entry, sections=sections, project=project,
                   project_text=_short_url(project))
        if request.headers.get("hx-request"):
            return templates.TemplateResponse(request, "_notes.html", dict(ctx, modal=True))
        return page(request, "notes.html", active=KINDS[kind][0], modal=False,
                    back=KINDS[kind][0], **ctx)

    # -- icons --
    @app.get("/icons/{kind}/{key}")
    def icon(kind: str, key: str):
        entry = backend.entry(kind, key)
        found = icons.cached(entry) if entry else None
        if not found:
            return Response(status_code=404)
        data, media = found
        return Response(data, media_type=media,
                        headers={"Cache-Control": "private, max-age=3600",
                                 "Content-Security-Policy": "default-src 'none'; sandbox"})

    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    # Outermost: behind a trusted reverse proxy, the real visitor's address (X-Forwarded-For)
    # replaces the proxy's, so the wrong-password count is per visitor, not one for everyone.
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=settings.trusted_proxies)
    return app


def wants_board(request: Request) -> bool:
    """An htmx request for the board alone (a search, a filter, the refresh while checking),
    not a page load (htmx's history restore asks for the whole page)."""
    return (request.headers.get("hx-request") == "true" and request.headers.get("hx-target") == "board"
            and not request.headers.get("hx-history-restore-request"))


def _start_up(backend, checker):
    """A real server's first jobs: the online emulator list (once a day, shared with the
    command line), then the checks that are due and the disk space."""
    try:
        T.check_online()
    except Exception as e:                       # never stops the server
        log.warning("Couldn't check the online emulator list: %s", e)
    checker.check_stale(backend.followed_entries())
    backend.measure()


def _short_url(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", url or "").rstrip("/")


def _duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    minutes = (seconds + 59) // 60
    return f"{minutes} minute{'s' if minutes != 1 else ''}"
