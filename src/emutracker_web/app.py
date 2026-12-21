# SPDX-License-Identifier: GPL-3.0-or-later
"""The web app: `create_app(settings)` builds it (the tests build it with their own settings
and clock).

Every request passes three checks, in this order:
  1. a change (POST and the like) must come from this site's own pages (Origin / Referer);
  2. without a session only the sign-in page, /healthz and /static are reachable;
  3. every answer gets the security headers (a strict Content-Security-Policy and friends).
"""

import asyncio
import datetime as dt
import json
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Form, Request
from fastapi.responses import (FileResponse, JSONResponse, PlainTextResponse, RedirectResponse,
                               Response, StreamingResponse)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from emutracker import tracker as T
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from . import __version__, dashboard, files, follow, notes, own, plans, prefs, problems
from .schedule import Schedule, zone
from .activity import ActivityLog, Tee
from .auth import REMEMBER_SECONDS, TRIES, LockOut, SessionStore, password_ok
from .backend import KINDS, Backend, channels_of
from .icons import Icons
from .jobs import Busy, Downloads
from .releases import Checker, ReleaseStore
from .updates import Updates, releases_page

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

# The tabs in the top bar: the three dashboards, Follow and Settings.
TABS = [(href, title) for href, title in KINDS.values()] + [("/follow", "Follow"), ("/settings", "Settings")]

log = logging.getLogger("emutracker_web")

TRIMMING = "Old versions are being trimmed. Try again when that has finished."
BUSY = ("Another copy of Emu Tracker (the desktop app or the command line) is working on the "
        "collection. Try again when it has finished.")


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
    sessions = SessionStore(settings.web_dir / "sessions.json", clock, settings.user,
                            settings.password if settings.auth else "")
    lockout = LockOut(clock)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    backend = Backend(settings, clock)
    activity = ActivityLog(clock)
    checker = Checker(ReleaseStore(settings.web_dir / "releases.json", clock),
                      settings.web_dir / "projects.json", clock, report=activity.add)
    icons = Icons(settings.web_dir / "icons", clock)
    downloads = Downloads(backend, checker, activity)
    own_checks = own.Checks(clock)
    sched = Schedule(backend, checker, downloads, activity, clock)
    token = prefs.Token(clock)
    updates = Updates(clock, report=activity.add)
    sched.updates = updates
    app.state.settings = settings
    app.state.sessions = sessions
    app.state.lockout = lockout
    app.state.backend, app.state.checker, app.state.icons = backend, checker, icons
    app.state.activity, app.state.downloads = activity, downloads
    app.state.own_checks = own_checks
    app.state.schedule, app.state.token = sched, token
    app.state.updates = updates
    app.state.live_seconds = LIVE_SECONDS
    templates.env.globals["human"] = plans.human
    if background:
        # what Emu Tracker prints (checks, downloads) also goes to the activity log
        sys.stdout = Tee(activity, sys.__stdout__)
        activity.add(f"Emu Tracker web {__version__} started")
        threading.Thread(target=_start_up, args=(backend, checker, updates), name="start-up",
                         daemon=True).start()
        sched.start_loop()

    def current_user(request: Request) -> str | None:
        if not settings.auth:
            return settings.user
        return sessions.user_for(request.cookies.get(COOKIE))

    def theme_of(request: Request) -> str:
        """This browser's choice (the moon / sun button), else Settings > Appearance."""
        theme = request.cookies.get(THEME_COOKIE)
        return theme if theme in THEMES else prefs.theme_of(backend.webui())

    def page(request: Request, name: str, status: int = 200, **context) -> Response:
        context.setdefault("user", current_user(request))
        context.update(theme=theme_of(request), version=__version__, auth=settings.auth,
                       tabs=TABS, new_version=updates.latest())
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
                activity.add(f"Sign-in locked for {_duration(locked)} after {TRIES} wrong "
                             f"passwords from {addr}")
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

    # -- the Follow page --
    def follow_page(request, choices, kind="emulator", saved=False, status=200, news="", added=""):
        return page(request, "follow.html", status=status, title="Follow", active="/follow",
                    kind=kind if kind in KINDS else "emulator", saved=saved, news=news,
                    added=added, checking=checker.any_busy(),
                    **follow.context(backend, checker, choices))

    @app.get("/follow/status")
    def follow_status():
        """The Status column, for the page to update while checks run (JSON; drawn with
        textContent, so nothing in it is read as HTML)."""
        rows = {}
        for kind in KINDS:
            rows.update(follow.statuses(backend, checker, kind))
        return JSONResponse({"busy": checker.any_busy(), "rows": rows})

    @app.get("/follow")
    def show_follow(request: Request, kind: str = "emulator", saved: str = "", added: str = "",
                    removed: str = ""):
        news = ""
        if added:
            entry = backend.entry(kind, added)
            news = f"Added {entry.name}." if entry else ""
        elif removed:
            news = f"Removed {removed[:60]}: its files stay in your collection."
        return follow_page(request, follow.current(backend), kind, saved=bool(saved), news=news,
                           added=added)

    @app.post("/follow")
    async def save_follow(request: Request):
        form = await request.form()
        kind = form.get("kind", "emulator")
        kind = kind if kind in KINDS else "emulator"
        choices = follow.from_form(backend, form)
        if choices.errors:
            return follow_page(request, choices, kind, status=400)
        follow.save(backend, choices)
        pairs = backend.followed_entries()
        n = len(pairs)
        activity.add(f"Follow choices saved: {n} entr{'y' if n == 1 else 'ies'} followed")
        checker.check_stale(pairs)                     # what's newly followed, at once
        return RedirectResponse("/follow?" + urlencode({"kind": kind, "saved": 1}), status_code=303)

    # -- your own entries: the Add window, Add, Remove --
    def own_window(request, kind, c=None, error="", status=200, **typed):
        kind = kind if kind in KINDS else "emulator"
        ctx = dict(kind=kind, what=T.CUSTOM_WHAT[kind], c=c, error=error, oses=T.ALL_OSES,
                   human=plans.human,
                   entry_name=typed.get("name", c.name if c else ""),
                   about=typed.get("about", c.about if c else ""),
                   follow_it=typed.get("follow", c.follow if c else True),
                   entry_version=typed.get("version", c.version if c else ""),
                   link=typed.get("link", c.link if c else ""))
        if request.headers.get("hx-request"):           # (htmx doesn't show 4xx answers)
            return templates.TemplateResponse(request, "_own.html", ctx)
        return page(request, "own.html", status=status, title=f"Add your own {ctx['what']}",
                    active="/follow", modal=False, **ctx)

    def typed(form):
        return dict(name=(form.get("name") or "").strip()[:100], about=(form.get("about") or "")[:300],
                    follow=form.get("follow") in ("on", "1") if "name" in form else True, version=(form.get("version") or "")[:40])

    @app.get("/own/add")
    def own_add_window(request: Request, kind: str = "emulator"):
        return own_window(request, kind)

    @app.post("/own/check")
    async def own_check(request: Request):
        form = await request.form()
        kind = form.get("kind", "emulator")
        kind = kind if kind in KINDS else "emulator"
        action = form.get("action") or "check"
        prev = own_checks.get(form.get("check"))
        if prev and prev.state == "files" and (action == "more" or action.startswith("drop:")):
            rows = [(l.url, form.get(f"os_{i}") or l.os) for i, l in enumerate(prev.links)]
            if action == "more" and (form.get("more") or "").strip():
                rows.append(((form.get("more") or "").strip()[:2000], ""))
            elif action.startswith("drop:") and action[5:].isdigit():
                rows = [r for i, r in enumerate(rows) if i != int(action[5:])]
            if not rows:
                return own_window(request, kind, **typed(form), link="")
            c = own_checks.start(kind, prev.link, rows, **typed(form))
        else:
            c = own_checks.start(kind, (form.get("link") or "")[:2000], **typed(form))
        return own_window(request, kind, c)

    @app.get("/own/check/{check_id}")
    def own_check_result(request: Request, check_id: str):
        c = own_checks.get(check_id)
        if c is None:
            return own_window(request, "emulator", error="That check has expired: paste the link again.")
        return own_window(request, c.kind, c)

    @app.post("/own/add")
    async def own_add(request: Request):
        form = await request.form()
        c = own_checks.get(form.get("check"))
        kind = c.kind if c else form.get("kind", "emulator")
        values = typed(form)
        os_choices = {int(k[3:]): v for k, v in form.items() if k.startswith("os_") and k[3:].isdigit()}
        try:
            cfg = own.entry_cfg(c, values["name"], values["about"], values["version"], kind, os_choices)
            key = backend.add_own(cfg, kind)
        except T.FolderBusy:
            return own_window(request, kind, c, status=409, **values,
                              error="Another copy of Emu Tracker is working on the collection. Try again when it's done.")
        except (ValueError, OSError) as e:
            return own_window(request, kind, c, status=400, **values, error=own.sentence(e))
        entry = backend.entry(kind, key)
        activity.add(f"Added your own {T.CUSTOM_WHAT[kind]}: {entry.name}")
        if values["follow"]:
            chosen = backend.followed()
            chosen[entry.id] = "stable"
            backend.save_webui(follow=chosen)
            checker.check(entry, False)
        url = "/follow?" + urlencode({"kind": kind, "added": key}) + f"#f-{kind}-{key}"
        if request.headers.get("hx-request"):
            return Response(status_code=204, headers={"HX-Redirect": url})
        return RedirectResponse(url, status_code=303)

    @app.get("/ask/remove/{kind}/{key}")
    def ask_remove(request: Request, kind: str, key: str):
        entry = backend.entry(kind, key)
        if entry is None or not entry.cfg.get("custom"):
            return PlainTextResponse("No such entry of your own.", status_code=404)
        back = "/follow?" + urlencode({"kind": kind})
        if downloads.latest_for(entry.id) and downloads.latest_for(entry.id).active:
            return ask(request, f"Remove {entry.name}?", [], [
                f"{entry.name} is downloading. Wait for it to finish, or cancel it, then remove it."],
                [], no="Close", back=back, active="/follow")
        folder = f"{T.folder_of(backend.root, kind).name}/{entry.name}"
        return ask(request, f"Remove {entry.name}?", [], [
            f"It comes off the list here, in the desktop app and on the command line. Its files "
            f"stay in your collection, in {folder}.",
            "To change where its releases come from, remove it and add it again."],
            [{"url": f"/own/remove/{kind}/{key}", "label": "Remove", "style": "warn", "fields": {},
              "include": "", "target": "this", "swap": "none"}], no="Keep it", back=back,
            active="/follow")

    @app.post("/own/remove/{kind}/{key}")
    def own_remove(request: Request, kind: str, key: str):
        entry = backend.entry(kind, key)
        if entry is None or not entry.cfg.get("custom"):
            return PlainTextResponse("No such entry of your own.", status_code=404)
        job = downloads.latest_for(entry.id)
        if job is not None and job.active:
            return PlainTextResponse(f"{entry.name} is downloading: wait for it, or cancel it first.",
                                     status_code=409)
        try:
            backend.remove_own(entry)
        except T.FolderBusy:
            return PlainTextResponse("Another copy of Emu Tracker is working on the collection. "
                                     "Try again when it's done.", status_code=409)
        activity.add(f"Removed your own {T.CUSTOM_WHAT[kind]}: {entry.name} (its files stay)")
        url = "/follow?" + urlencode({"kind": kind, "removed": entry.name})
        if request.headers.get("hx-request"):
            return Response(status_code=204, headers={"HX-Redirect": url})
        return RedirectResponse(url, status_code=303)

    # -- Settings --
    def settings_page(request, choices=None, status=200, saved="", token_error=""):
        choices = choices or prefs.current(backend)
        state = sched.state()
        if prefs.Token.saved() and token.result is None and not token.checking:
            token.check()                     # once after start-up: is it still working?
        nxt = sched.next_run() if not choices.errors else None
        if backend.collection_usage is None:
            backend.measure()
        _tz, tz_name, tz_set = zone()
        return page(request, "settings.html", status=status, title="Settings", active="/settings",
                    choices=choices, saved=saved, token_error=token_error, themes=prefs.THEMES,
                    next_run=_when(nxt, clock) if nxt else "", running=sched.running,
                    last_run=_when(state.get("last_run"), clock), last_result=state.get("last_result", ""),
                    last_trim=_when(state.get("last_trim"), clock), last_trim_text=state.get("last_trim_text", ""),
                    tz_name=tz_name, tz_set=tz_set, usage=backend.collection_usage,
                    tz_unknown="" if tz_set else os.environ.get("TZ", "").strip()[:60],
                    keep_old=backend.download_settings()["keep_old"],
                    token_env=prefs.Token.from_env(), token_saved=prefs.Token.saved(),
                    token_result=token.result, token_checking=token.checking,
                    token_url=T.token_create_url(), token_env_name=T.TOKEN_ENV,
                    data_dir=str(settings.data_dir), config_dir=str(settings.config_dir),
                    on_server=prefs.server_paths([settings.data_dir, settings.config_dir]),
                    about=prefs.about(backend))

    @app.get("/release-notes")
    def release_notes(request: Request):
        """What's new: the versions newer than this one (with how to update the container),
        then this version's own notes. GitHub's releases, as the daily check last found them."""
        if updates.releases is None and not request.headers.get("hx-request"):
            updates.check_soon()                     # not fetched yet (or failed): the page asks again
        return page(request, "release_notes.html", title="Release notes", active="",
                    newer=updates.newer(), mine=updates.mine(), fetched=updates.releases is not None,
                    checking=updates.checking,
                    error=updates.error, render=notes.render, releases_page=releases_page)

    @app.get("/settings")
    def show_settings(request: Request, saved: str = ""):
        return settings_page(request, saved=saved[:20])

    @app.post("/settings")
    async def save_settings(request: Request):
        form = await request.form()
        choices = prefs.from_form(form)
        if choices.errors:
            return settings_page(request, choices, status=400)
        before = prefs.current(backend).schedule
        prefs.save(backend, choices)
        if choices.schedule != before:
            sched.armed()
            activity.add("Schedule: " + (f"every day at {choices.schedule['time']}"
                                         + (", then trim old versions" if choices.schedule["trim"] else "")
                                         if choices.schedule["on"] else "off"))
        response = RedirectResponse("/settings?saved=settings", status_code=303)
        # the theme chosen here shows at once: this browser's own choice (the top bar's
        # moon / sun button) is forgotten
        response.delete_cookie(THEME_COOKIE, path="/")
        return response

    @app.post("/settings/token")
    def save_token(request: Request, token_text: str = Form("", alias="token")):
        if prefs.Token.from_env():
            return PlainTextResponse(f"The token is set in the container's settings ({T.TOKEN_ENV}).",
                                     status_code=409)
        try:
            token.save(token_text[:300])
        except ValueError as e:
            return settings_page(request, status=400, token_error=str(e))
        except OSError as e:
            return settings_page(request, status=500, token_error=f"Couldn't save the token: {e}")
        activity.add("GitHub token saved")
        token.wait(8)                         # GitHub's answer, usually in a second
        if token.result and token.result[0]:
            n = checker.retry_failed(backend.followed_entries())
            if n:
                activity.add(f"Checking again the {n} release{'' if n == 1 else 's'} that couldn't be checked")
        return RedirectResponse("/settings?saved=token#token", status_code=303)

    @app.get("/settings/token-status")
    def token_status(request: Request):
        return templates.TemplateResponse(request, "_token_status.html", dict(
            token_checking=token.checking, token_result=token.result))

    @app.post("/settings/token/remove")
    def remove_token(request: Request):
        if prefs.Token.from_env():
            return PlainTextResponse(f"The token is set in the container's settings ({T.TOKEN_ENV}).",
                                     status_code=409)
        token.remove()
        activity.add("GitHub token removed")
        return RedirectResponse("/settings?saved=token-removed#token", status_code=303)

    @app.get("/ask/trim")
    def ask_trim(request: Request):
        keep = backend.download_settings()["keep_old"]
        if sched.running or downloads.downloading():
            return ask(request, "Trim old versions later", [], [
                "Downloads are going on, and they move old versions into _archive. Trim when "
                "they've finished."], [], no="Close", back="/settings")
        if not keep:
            return ask(request, "Nothing to trim", [], [
                "Every old version is kept: Keep old versions on the Follow page is 0 (keep all). "
                "Set how many to keep there first."], [], no="Close", back="/settings")
        versions, size = sched.trim_preview()
        if not versions:
            return ask(request, "Nothing to trim", [], [
                f"No project has more than {keep} old version{'' if keep == 1 else 's'} in _archive."],
                [], no="Close", back="/settings")
        return ask(request, "Trim old versions now?", [], [
            f"This keeps the {keep} newest old version{'' if keep == 1 else 's'} of each project and "
            f"deletes the rest from _archive: {versions} version{'' if versions == 1 else 's'}, "
            f"{plans.human(size)}. Current versions aren't touched."],
            [{"url": "/trim", "label": f"Delete {versions} old version{'' if versions == 1 else 's'}",
              "style": "warn", "fields": {}, "include": "", "target": "this", "swap": "none"}],
            back="/settings")

    @app.post("/trim")
    def trim(request: Request):
        if downloads.downloading() or not sched.trim_now():
            return PlainTextResponse("Downloads or a trim are going on: try again when they've "
                                     "finished.", status_code=409)
        url = "/settings?saved=trim"
        if request.headers.get("hx-request"):
            return Response(status_code=204, headers={"HX-Redirect": url})
        return RedirectResponse(url, status_code=303)

    @app.get("/ask/signout-all")
    def ask_signout_all(request: Request):
        return ask(request, "Sign out on all devices?", [], [
            "Every browser signed in to Emu Tracker, this one too, has to sign in again."],
            [{"url": "/signout-all", "label": "Sign out everywhere", "style": "warn", "fields": {},
              "include": "", "target": "this", "swap": "none"}], back="/settings")

    @app.post("/signout-all")
    def signout_all(request: Request):
        n = sessions.end_all()
        activity.add(f"Signed out on all devices ({n} session{'' if n == 1 else 's'})")
        url = "/signin"
        if request.headers.get("hx-request"):
            response = Response(status_code=204, headers={"HX-Redirect": url})
        else:
            response = RedirectResponse(url, status_code=303)
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax", secure=is_https(request))
        return response

    # -- the dashboards: Emulators, Launchers, Tools --
    def board_context(kind, query, filt):
        query = (query or "")[:100]
        b = dashboard.board(backend, checker, icons, downloads, kind, query, filt)
        if backend.usage is None and not backend.measuring:
            backend.measure()
        href, title = KINDS[kind]
        return dict(b=b, kind=kind, page_url=href, title=title, filters=dashboard.FILTERS,
                    strip=dashboard.status_strip(backend, checker, clock),
                    followed_any=bool(b.tiles) or bool(backend.followed()),
                    followed_here=bool(backend.followed_entries(kind)),
                    follow_saved=backend.follow_saved(),
                    banners=problems.current(settings, downloads, checker.store, clock()),
                    has_token=bool(T.GITHUB.get("token")),
                    **side_context())

    def side_context():
        jobs = downloads.listing()
        return dict(jobs=jobs, finished=any(not j.active for j in jobs),
                    active_jobs=sum(j.active for j in jobs), lines=activity.last())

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

    def after_change(request: Request, tab, q, filt):
        """The answer to a button: the board of the tab you're on (htmx), nothing (htmx
        elsewhere: the live updates show it), or back to the tab (no htmx)."""
        tab = tab if tab in KINDS else "emulator"
        if wants_board(request):
            return board_answer(request, tab, q, filt)
        if request.headers.get("hx-request"):
            return Response(status_code=204)
        query = urlencode({k: v for k, v in (("q", q), ("filter", filt)) if v and v != "all"})
        return RedirectResponse(KINDS[tab][0] + ("?" + query if query else ""), status_code=303)

    @app.post("/check")
    def check_all(request: Request, tab: str = Form("emulator"), q: str = Form(""),
                  filter: str = Form("all")):
        """Check now: every entry you follow, whatever the last check's age."""
        backend.on_disk(fresh=True)
        for entry, channels in backend.followed_entries():
            for nightly in channels:
                checker.check(entry, nightly)
        backend.measure()
        activity.add("Checking everything you follow for new releases")
        return after_change(request, tab, q, filter)

    @app.post("/check/{kind}/{key}")
    def check_one(request: Request, kind: str, key: str, tab: str = Form(""), q: str = Form(""),
                  filter: str = Form("all")):
        entry = backend.entry(kind, key)
        if entry is None:
            return PlainTextResponse("No such entry.", status_code=404)
        for nightly in followed_channels(entry):
            checker.check(entry, nightly)
        return after_change(request, tab or kind, q, filter)

    # -- downloads --
    def start(steps):
        for s in steps:
            downloads.enqueue(s.entry, s.nightly, s.names, s.label)
        backend.on_disk(fresh=True)

    def ask(request: Request, question, steps, text, buttons, no="Not now", back="/", active=None,
            rows=(), no_url=""):
        """A question asked first (a window, or a page of its own without htmx). rows: a
        short table instead of steps ([(what, detail, size)]); no_url: the "no" button opens
        this in the window (htmx) instead of closing it, e.g. back to the Files window."""
        ctx = dict(question=question, steps=steps, text=text, buttons=buttons, no=no, back=back,
                   rows=rows, no_url=no_url)
        if request.headers.get("hx-request"):
            return templates.TemplateResponse(request, "_ask.html", dict(ctx, modal=True))
        return page(request, "ask.html", active=active or back, modal=False, **ctx)

    def size_text(steps):
        files, size, unsized, unknown = plans.summary(steps)
        text = f"{files} file{'' if files == 1 else 's'}" + (f", about {plans.human(size)}" if size else "")
        if unsized and unsized == files:            # (unsized files are among the files)
            text += " (the site doesn't publish their sizes)" if files > 1 else \
                " (the site doesn't publish its size)"
        elif unsized:
            text += f" ({unsized} of them without a published size)"
        if unknown:
            text += f"; {unknown} release{'' if unknown == 1 else 's'} not checked yet (sizes unknown)"
        return text + "."

    @app.get("/ask/update-all")
    def ask_update_all(request: Request, kind: str = "emulator"):
        settings_ = backend.download_settings()
        steps = plans.waiting(plans.update(backend, checker.store, settings_, backend.followed_entries()))
        back = KINDS.get(kind, KINDS["emulator"])[0]
        if not steps:
            return ask(request, "Everything is up to date", [], [
                "Nothing you follow has a newer release than the files you have. Check now "
                "looks for new releases."], [], no="Close", back=back)
        n = len({s.entry.id for s in steps})
        hoard = plans.hoarding(settings_)
        text = [size_text(steps)]
        text.append("Every build, stable and nightly, is downloaded (data hoard)." if hoard else
                    "The versions you have now move to each entry's _archive folder."
                    if settings_["old_versions"] == "archive" else
                    "The versions you have now are deleted.")
        return ask(request, f"Update {n} entr{'y' if n == 1 else 'ies'}?", steps, text,
                   [{"url": "/update-all", "label": "Start updates", "style": "go", "fields": {}}],
                   back=back)

    @app.post("/update-all")
    def update_all(request: Request, tab: str = Form("emulator"), q: str = Form(""),
                   filter: str = Form("all")):
        settings_ = backend.download_settings()
        steps = plans.waiting(plans.update(backend, checker.store, settings_, backend.followed_entries()))
        start(steps)          # the same list the question showed: only what has something to get
        activity.add(f"Update all: {len(steps)} job{'' if len(steps) == 1 else 's'} queued")
        return after_change(request, tab, q, filter)

    @app.get("/ask/download-all/{kind}")
    def ask_download_all(request: Request, kind: str):
        if kind not in KINDS:
            return PlainTextResponse("No such list.", status_code=404)
        settings_ = backend.download_settings()
        steps = plans.waiting(plans.download_missing(backend, checker.store, settings_,
                                                     backend.followed_entries(kind)))
        what, back = KINDS[kind][1].lower(), KINDS[kind][0]
        if not steps:
            return ask(request, "Nothing new to download", [], [
                f"Every one of the {what} you follow has files already. Update all gets their "
                f"newer versions; Follow is where you choose more."], [], no="Close", back=back)
        n = len({s.entry.id for s in steps})
        oses = ", ".join(settings_["oses"]) or "no operating systems"
        text = [f"Every build of the latest release for {oses}, for the {what} you follow that "
                f"you don't have yet. " + size_text(steps),
                "Extra files (source code, debug symbols...) are " +
                ("included." if settings_["collection"] == "hoard" else "skipped.")]
        return ask(request, f"Download {n} {what[:-1] if n == 1 else what}?", steps, text,
                   [{"url": f"/download-all/{kind}", "label": "Start downloads", "style": "primary", "fields": {}}],
                   back=back)

    @app.post("/download-all/{kind}")
    def download_all(request: Request, kind: str, tab: str = Form(""), q: str = Form(""),
                     filter: str = Form("all")):
        if kind not in KINDS:
            return PlainTextResponse("No such list.", status_code=404)
        settings_ = backend.download_settings()
        steps = plans.waiting(plans.download_missing(backend, checker.store, settings_,
                                                     backend.followed_entries(kind)))
        start(steps)
        activity.add(f"Download all ({KINDS[kind][1].lower()}): {len(steps)} job{'' if len(steps) == 1 else 's'} queued")
        return after_change(request, tab or kind, q, filter)

    @app.get("/ask/download/{kind}/{key}")
    def ask_download(request: Request, kind: str, key: str):
        entry = backend.entry(kind, key)
        if entry is None:
            return PlainTextResponse("No such entry.", status_code=404)
        settings_ = backend.download_settings()
        steps = plans.download(backend, checker.store, settings_, entry, followed_channels(entry))
        oses = ", ".join(settings_["oses"]) or "no operating systems"
        text = [f"Every build of the latest release for {oses}. " + size_text(steps),
                "Extra files (source code, debug symbols...) are " +
                ("included." if settings_["collection"] == "hoard" else "skipped.")]
        return ask(request, f"Download {entry.name}?", steps, text,
                   [{"url": f"/download/{kind}/{key}", "label": "Download", "style": "go",
                     "fields": {"what": "all"}}], back=KINDS[kind][0])

    @app.post("/download/{kind}/{key}")
    def download(request: Request, kind: str, key: str, what: str = Form("update"),
                 tab: str = Form(""), q: str = Form(""), filter: str = Form("all")):
        """Update (the newer versions of your files) or, what=all, Download (every build)."""
        entry = backend.entry(kind, key)
        if entry is None:
            return PlainTextResponse("No such entry.", status_code=404)
        settings_ = backend.download_settings()
        pairs = [(entry, followed_channels(entry))]
        steps = (plans.download(backend, checker.store, settings_, entry, pairs[0][1]) if what == "all"
                 else plans.update(backend, checker.store, settings_, pairs))
        start(steps)
        return after_change(request, tab or kind, q, filter)

    @app.post("/jobs/{job_id}/{action}")
    def job_action(request: Request, job_id: int, action: str, tab: str = Form(""),
                   q: str = Form(""), filter: str = Form("all")):
        """Pause / resume / cancel a download; resume also runs a failed one again."""
        job = downloads.get(job_id)
        if job is None or action not in ("pause", "resume", "cancel"):
            return PlainTextResponse("No such download.", status_code=404)
        if action == "resume":
            downloads.resume(job_id)
        else:
            downloads.stop(job_id, action)
        return after_change(request, tab or job.entry.kind, q, filter)

    @app.post("/jobs/clear")
    def clear_jobs(request: Request):
        downloads.clear_finished()
        return after_change(request, "", "", "all")

    @app.get("/ask/cancel/{job_id}")
    def ask_cancel(request: Request, job_id: int):
        job = downloads.get(job_id)
        if job is None or not job.active:
            return PlainTextResponse("No such download.", status_code=404)
        f = job.current
        done = f"The {plans.human(f['done'])} downloaded so far" if f and f["done"] else "What's downloaded so far"
        buttons = [{"url": f"/jobs/{job_id}/cancel", "label": "Cancel download", "style": "warn", "fields": {}}]
        if job.state != "paused":
            buttons.insert(0, {"url": f"/jobs/{job_id}/pause", "label": "Pause instead",
                               "style": "dark", "fields": {}})
        return ask(request, f"Cancel {job.title}?", [],
                   [f"{done} will be deleted. Pause keeps it, so the download can carry on later."],
                   buttons, no="Keep downloading" if job.state != "paused" else "Keep it paused",
                   back=KINDS[job.entry.kind][0])

    # -- live updates: the Downloads column and the activity log --
    @app.get("/events")
    async def events(request: Request):
        """Server-Sent Events: the Downloads list and the activity log, sent again when they
        change (at most twice a second). Ends after a while; the browser reconnects at once,
        which also checks the sign-in again."""
        async def stream():
            seen, beat = (-1, -1), time.monotonic()
            ends = time.monotonic() + app.state.live_seconds
            yield "retry: 3000\n\n"
            while True:
                now = (downloads.version, activity.version)
                if now != seen:
                    side = side_context()
                    if now[0] != seen[0]:
                        html = templates.get_template("_jobs.html").render(side)
                        yield _sse("jobs", {"html": html, "active": side["active_jobs"]})
                    if now[1] != seen[1]:
                        html = templates.get_template("_activity.html").render(side)
                        yield _sse("activity", {"html": html})
                    seen, beat = now, time.monotonic()
                elif time.monotonic() - beat > 15:
                    yield ": still here\n\n"
                    beat = time.monotonic()
                if time.monotonic() >= ends or await request.is_disconnected():
                    return
                await asyncio.sleep(0.5)
        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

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

    # -- Downloads as a page of its own (phones: the bottom bar's Downloads) --
    @app.get("/downloads")
    def downloads_page(request: Request):
        return page(request, "downloads.html", active="/downloads", side_page=True, **side_context())

    # -- the Files panel: Download a copy, Delete (asks first), Delete all files --
    def files_window(request, entry, done="", problem=""):
        shown = files.listing(entry, backend.root, settings.data_dir,
                              prefs.server_paths([settings.data_dir]))
        ctx = dict(entry=entry, listing=shown, human=plans.human, done=done, problem=problem)
        if request.headers.get("hx-request"):
            return templates.TemplateResponse(request, "_files.html", dict(ctx, modal=True))
        return page(request, "files.html", active=KINDS[entry.kind][0], modal=False,
                    back=KINDS[entry.kind][0], **ctx)

    @app.get("/files/{kind}/{key}")
    def show_files(request: Request, kind: str, key: str):
        entry = backend.entry(kind, key)
        if entry is None:
            return PlainTextResponse("No such entry.", status_code=404)
        return files_window(request, entry)

    def files_url(entry):
        return f"/files/{entry.kind}/{entry.key}"

    def cant_delete(entry):
        """Why deleting has to wait (a sentence), or "" if it can go ahead."""
        if downloads.active_for(entry.id):
            return (f"{entry.name} is downloading. Wait for it to finish, or cancel it, then "
                    f"delete its files.")
        if downloads.held or sched.running == "trim":
            return TRIMMING
        return ""

    def busy_text(entry, e):
        """The sentence for jobs.Busy from downloads.deleting."""
        return cant_delete(entry) or (TRIMMING if e.why == "tidying" else
                                      f"{entry.name} is downloading. Try again when it has finished.")

    def comes_back(entry, one):
        """What happens to deleted current files next, for the Collection setting."""
        them, name = "it" if one else "them", entry.name
        if not backend.follow_saved() and not one:
            return (f"Until the Follow page is saved, Emu Tracker follows what's in your "
                    f"collection, so {name} isn't followed after this.")
        if entry.id not in backend.followed():
            return "" if one else f"You don't follow {name}, so nothing downloads them again."
        if plans.hoarding(backend.download_settings()):
            return (f"Your collection is a data hoard, so Update all and the daily run (if it's on) "
                    f"download {them} again" + ("." if one else ", unless you stop following it."))
        if one:
            return "Your collection is Normal, so it stays deleted: Update only replaces files you have."
        return (f"You still follow {name}. Your collection is Normal, so they stay deleted: the card "
                f"shows Download, and Download or Download all bring them back.")

    def after_delete(request, entry, done):
        backend.on_disk(fresh=True)          # the cards and the Follow page see it at once
        backend.measure()
        activity.add(done)
        if request.headers.get("hx-request"):
            answer = files_window(request, entry, done=done)
            answer.headers["HX-Trigger"] = "files-changed"     # the board redraws its cards
            return answer
        return RedirectResponse(files_url(entry), status_code=303)

    def delete_button(url, label, style, fields=None, left=False):
        return {"url": url, "label": label, "style": style, "fields": fields or {}, "include": "",
                "target": "#modal", "swap": "innerHTML", "close": False, "left": left}

    @app.get("/ask/delete-file/{kind}/{key}")
    def ask_delete_file(request: Request, kind: str, key: str, path: str = ""):
        entry = backend.entry(kind, key)
        f = files.lookup(entry, backend.root, path)
        if f is None:
            return PlainTextResponse("That file isn't in the collection (any more).", status_code=404)
        base = f.name.rsplit("/", 1)[-1]
        back = files_url(entry)
        why = cant_delete(entry)
        if why:
            return ask(request, f"Delete {base}?", [], [why], [], no="Back", back=back, no_url=back)
        where = f.path.rsplit("/", 1)[0] if "/" in f.path else entry.folder(backend.root).name
        text = [(f"An older version of {entry.name} ({f.version or 'unknown version'}, in {where}), "
                 if f.archived else f"The current {entry.name} {f.version} (in {where}), ")
                + f"{plans.human(f.size)}. It's deleted from the server for good; this can't be undone."]
        if not f.archived and comes_back(entry, True):
            text.append(comes_back(entry, True))
        return ask(request, f"Delete {base}?", [], text,
                   [delete_button(f"{back}/delete", "Delete", "warn", {"path": f.path})],
                   no="Cancel", back=back, no_url=back)

    @app.post("/files/{kind}/{key}/delete")
    def delete_file(request: Request, kind: str, key: str, path: str = Form("")):
        entry = backend.entry(kind, key)
        if entry is None:
            return PlainTextResponse("No such entry.", status_code=404)
        why = cant_delete(entry)
        if why:
            return files_window(request, entry, problem=why)
        try:
            with downloads.deleting(entry.id):
                f = T.delete_file(backend.root, entry.folder(backend.root), path)
        except Busy as e:
            return files_window(request, entry, problem=busy_text(entry, e))
        except FileNotFoundError:
            return files_window(request, entry, problem="That file isn't in the collection any more.")
        except T.FolderBusy:
            return files_window(request, entry, problem=BUSY)
        except OSError as e:
            return files_window(request, entry, problem=f"Couldn't delete it: {e.strerror or e}")
        return after_delete(request, entry, f"Deleted {f.name.rsplit('/', 1)[-1]} ({entry.name}"
                                            f"{', ' + f.version if f.version else ''}, {plans.human(f.size)})")

    @app.get("/ask/delete-all/{kind}/{key}")
    def ask_delete_all(request: Request, kind: str, key: str):
        entry = backend.entry(kind, key)
        if entry is None:
            return PlainTextResponse("No such entry.", status_code=404)
        back = files_url(entry)
        question = f"Delete all {entry.name} files?"
        why = cant_delete(entry)
        stored = T.stored_files(entry.folder(backend.root))
        if why or stored.empty:
            return ask(request, question, [], [why or "There are no files to delete."], [],
                       no="Back", back=back, no_url=back)

        def count(fs):
            return (f"{len(fs)} file{'' if len(fs) == 1 else 's'} · "
                    f"{plans.human(sum(f.size for f in fs))}")
        rows = [(files.channel_label(entry, ch), fs[0].version, count(fs)) for ch, fs in stored.current]
        if stored.older:
            rows.append(("Older versions (_archive)",
                         ", ".join(v or "unknown" for v, _ in stored.older),
                         count([f for _, fs in stored.older for f in fs])))
        text = [f"They're deleted from the server for good, freeing {plans.human(stored.size)}. "
                f"This can't be undone."]
        if stored.current and comes_back(entry, False):
            text.append(comes_back(entry, False))
        buttons = [delete_button(f"{back}/delete-all", "Delete files", "warn")]
        if backend.follow_saved() and entry.id in backend.followed():
            buttons.insert(0, delete_button(f"{back}/delete-all", "Delete and stop following", "del",
                                            {"unfollow": "1"}, left=True))
        return ask(request, question, [], text, buttons, no="Cancel", back=back, rows=rows,
                   no_url=back)

    @app.post("/files/{kind}/{key}/delete-all")
    def delete_all(request: Request, kind: str, key: str, unfollow: str = Form("")):
        entry = backend.entry(kind, key)
        if entry is None:
            return PlainTextResponse("No such entry.", status_code=404)
        why = cant_delete(entry)
        if why:
            return files_window(request, entry, problem=why)
        try:
            with downloads.deleting(entry.id):
                gone = T.delete_all(backend.root, entry.folder(backend.root))
        except Busy as e:
            return files_window(request, entry, problem=busy_text(entry, e))
        except T.FolderBusy:
            return files_window(request, entry, problem=BUSY)
        except OSError as e:
            return files_window(request, entry, problem=f"Couldn't delete everything: {e.strerror or e}")
        n = len(gone.files)
        done = f"Deleted all {entry.name} files ({n} file{'' if n == 1 else 's'}, {plans.human(gone.size)})"
        if unfollow == "1" and backend.follow_saved():
            chosen = backend.followed()
            if chosen.pop(entry.id, None) is not None:
                backend.save_webui(follow=chosen)
                done += f"; {entry.name} is no longer followed"
        return after_delete(request, entry, done)

    @app.get("/files/{kind}/{key}/get")
    def get_file(kind: str, key: str, path: str = ""):
        """A copy of one file the Files panel lists (only those: see files.find)."""
        entry = backend.entry(kind, key)
        found = files.find(entry, backend.root, path) if entry else None
        if found is None:
            return PlainTextResponse("That file isn't in the collection (any more).", status_code=404)
        return FileResponse(found, filename=found.name, media_type="application/octet-stream",
                            headers={"Cache-Control": "no-store"})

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


LIVE_SECONDS = 600          # an /events connection lasts this long, then the browser reconnects


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def wants_board(request: Request) -> bool:
    """An htmx request for the board alone (a search, a filter, the refresh while checking),
    not a page load (htmx's history restore asks for the whole page)."""
    return (request.headers.get("hx-request") == "true" and request.headers.get("hx-target") == "board"
            and not request.headers.get("hx-history-restore-request"))


def _start_up(backend, checker, updates=None):
    """A real server's first jobs: the online emulator list (once a day, shared with the
    command line; the schedule's loop keeps it up to date after that), a new version of this
    web UI, then the checks that are due and the disk space."""
    try:
        T.check_online()
    except Exception as e:                       # never stops the server
        log.warning("Couldn't check the online emulator list: %s", e)
    if updates:
        updates.check()
    checker.check_stale(backend.followed_entries())
    backend.measure()


def _when(stamp, clock=time.time) -> str:
    """A time to show: "today at 04:00", "tomorrow at 04:00", "yesterday at…" or a date, in the
    container's time zone. "" for none."""
    if not stamp:
        return ""
    tz = zone()[0]
    when = dt.datetime.fromtimestamp(float(stamp), tz)
    days = (when.date() - dt.datetime.fromtimestamp(clock(), tz).date()).days
    day = {0: "today", 1: "tomorrow", -1: "yesterday"}.get(days, when.strftime("%-d %b %Y"))
    return f"{day} at {when:%H:%M}"


def _short_url(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", url or "").rstrip("/")


def _duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    minutes = (seconds + 59) // 60
    return f"{minutes} minute{'s' if minutes != 1 else ''}"
