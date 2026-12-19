"""Lucky Draw History. Every page and data route needs a staff sign-in, checked on the server."""

from __future__ import annotations

import base64
import binascii
import hmac
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.fields import FIELDS
from app.phones import normalize_phone, phone_tokens
from app.ratelimit import client_ip, login_limiter, lookup_limiter
from app.session import (
    PHONE_COOKIE,
    PHONE_MAX_AGE,
    SESSION_COOKIE,
    admin_token_ok,
    configured_password,
    issue_admin_token,
    issue_phone_token,
    passwords_match,
    read_phone_token,
)
from app.store import format_sgt, store

logger = logging.getLogger(__name__)

BASE = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE / "templates"))

NO_MATCH = "No lucky draw records found for this designer number."
SEALED = "Sealed records: this number belongs to a homeowner. Only designer (ID) numbers can be checked here."
INVALID_NUMBER = "Enter an 8-digit phone number. Spaces, dashes, and a leading +65 are fine."
LOOKUP_LIMIT = "Too many lookups. Wait a minute and try again."
LOGIN_LIMIT = "Too many sign-in attempts. Wait a minute and try again."
BAD_PASSWORD = "That password is not correct."
NOT_CONFIGURED = "Sign-in is not set up on the server yet. Ask the administrator to set the admin password."
LOADING = "Winner history is still loading. Try again in a moment."
UNAVAILABLE = "Winner history is unavailable right now. Try again shortly."

# Reachable without signing in. None of these return winner data.
PUBLIC_PATHS = {"/login", "/admin/login", "/healthz", "/robots.txt", "/favicon.ico"}
# Built-in API docs stay switched off and answer 404 like any unknown path.
DOCS_PATHS = {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}
LOGIN_PATHS = {"/login", "/admin/login"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    if not configured_password():
        logger.error("ADMIN_PASSWORD is not set; every page stays locked (fail closed)")
    if os.environ.get("SKIP_STARTUP_REFRESH") != "1":
        store.start()
    yield
    store.stop()


app = FastAPI(title="Lucky Draw History", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")


def _secure(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return proto.split(",")[0].strip().lower() == "https"


def _set_cookie(response, request: Request, name: str, value: str, max_age: int | None = None) -> None:
    # Admin sessions stay 12 hours. The lookup cookie is short-lived so a later
    # visit (or a browser restoring /results) does not reopen the last number.
    if max_age is None:
        max_age = 12 * 60 * 60
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        httponly=True,
        secure=_secure(request),
        samesite="lax",
        path="/",
    )


def _clear_cookie(response, request: Request, name: str) -> None:
    response.delete_cookie(name, path="/", httponly=True, secure=_secure(request), samesite="lax")


def _render(request: Request, name: str, status_code: int = 200, **context):
    context.setdefault("title", "Lucky Draw History")
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def _basic_auth_ok(request: Request) -> bool:
    header = request.headers.get("authorization", "")
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic" or not encoded.strip():
        return False
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return False
    username, sep, password = decoded.partition(":")
    if not sep:
        return False
    expected_user = os.environ.get("ADMIN_USERNAME", "").strip()
    user_ok = True if not expected_user else hmac.compare_digest(username.encode("utf-8"), expected_user.encode("utf-8"))
    pass_ok = passwords_match(password, configured_password())
    return user_ok and pass_ok


def _is_signed_in(request: Request) -> bool:
    if not configured_password():
        return False
    if admin_token_ok(request.cookies.get(SESSION_COOKIE)):
        return True
    return _basic_auth_ok(request)


def _wants_html_page(request: Request) -> bool:
    if request.method not in ("GET", "HEAD"):
        return False
    accept = request.headers.get("accept", "")
    return "text/html" in accept or "application/xhtml+xml" in accept


def _is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path == "/static" or path.startswith("/static/")


def _harden(response: Response) -> Response:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'self'"
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@app.middleware("http")
async def require_sign_in(request: Request, call_next):
    # Runs before routing, so no handler, static file, or error page can send data first.
    path = request.scope.get("path", request.url.path)
    if path in DOCS_PATHS:
        return _harden(PlainTextResponse("Not found", status_code=404))
    if _is_public(path) or _is_signed_in(request):
        response = await call_next(request)
        return _harden(response)
    if not configured_password():
        if _wants_html_page(request):
            return _harden(RedirectResponse("/login", status_code=303))
        return _harden(JSONResponse({"detail": "Sign-in is not configured"}, status_code=503))
    if _wants_html_page(request):
        target = "/login"
        if path not in ("/", "") and request.method == "GET":
            target = "/login?next=" + quote(path, safe="/")
        return _harden(RedirectResponse(target, status_code=303))
    return _harden(JSONResponse({"detail": "Unauthorized"}, status_code=401, headers={"WWW-Authenticate": 'Basic realm="Lucky Draw History"'}))


def _safe_next(value: str) -> str:
    value = (value or "").strip()
    if not value.startswith("/") or value.startswith("//") or "\\" in value or value in LOGIN_PATHS:
        return "/"
    return value


def _event_options(rows: list[dict[str, str]]) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for row in rows:
        label = row.get("event") or "(No event)"
        counts[label] = counts.get(label, 0) + 1
    return list(counts.items())


def _event_label(row: dict[str, str]) -> str:
    return row.get("event") or "(No event)"


def _matches_query(row: dict[str, str], query: str) -> bool:
    text = query.strip()
    if not text:
        return True
    blob = " ".join(row.get(key, "") for key, _label in FIELDS).casefold()
    if text.casefold() in blob:
        return True
    number = normalize_phone(text)
    if not number:
        return False
    return number in phone_tokens(row.get("id_number", "")) | phone_tokens(row.get("homeowner_number", ""))


def _filter_rows(rows: list[dict[str, str]], *, phone: str | None, query: str, event: str) -> list[dict[str, str]]:
    chosen: list[dict[str, str]] = []
    for row in rows:
        if phone is not None:
            numbers = phone_tokens(row.get("id_number", ""))
            if phone not in numbers:
                continue
        if event and _event_label(row) != event:
            continue
        if not _matches_query(row, query):
            continue
        chosen.append({key: row.get(key, "") for key, _label in FIELDS})
    return chosen


def _is_homeowner_only(number: str) -> bool:
    rows, _updated, _err, _loaded = store.snapshot()
    designer = homeowner = False
    for row in rows:
        if number in phone_tokens(row.get("id_number", "")):
            designer = True
            break
        if number in phone_tokens(row.get("homeowner_number", "")):
            homeowner = True
    return homeowner and not designer


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(status_code=204)


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    return "User-agent: *\nDisallow: /\n"


@app.get("/login", response_class=HTMLResponse)
@app.get("/admin/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = ""):
    if _is_signed_in(request):
        return RedirectResponse(_safe_next(next), status_code=303)
    error = "" if configured_password() else NOT_CONFIGURED
    return _render(request, "login.html", title="Sign in \u00b7 Lucky Draw History", error=error, next=_safe_next(next) if next else "")


@app.post("/login")
@app.post("/admin/login")
def login(request: Request, password: str = Form(""), next: str = Form("")):
    if not login_limiter.allow(client_ip(request)):
        return _render(request, "login.html", status_code=429, title="Sign in \u00b7 Lucky Draw History", error=LOGIN_LIMIT, next=next)
    expected = configured_password()
    if not expected:
        return _render(request, "login.html", status_code=503, title="Sign in \u00b7 Lucky Draw History", error=NOT_CONFIGURED, next=next)
    if not passwords_match(password, expected):
        return _render(request, "login.html", status_code=401, title="Sign in \u00b7 Lucky Draw History", error=BAD_PASSWORD, next=next)
    response = RedirectResponse(_safe_next(next), status_code=303)
    _set_cookie(response, request, SESSION_COOKIE, issue_admin_token())
    return response


@app.post("/logout")
@app.post("/admin/logout")
def logout(request: Request):
    response = RedirectResponse("/login", status_code=303)
    _clear_cookie(response, request, SESSION_COOKIE)
    _clear_cookie(response, request, PHONE_COOKIE)
    return response


@app.get("/", response_class=HTMLResponse)
def lookup_form(request: Request, error: str = ""):
    # Always show the blank form on the bare site, even if a lookup cookie is still set.
    response = _render(request, "lookup.html", title="Lucky Draw History", error=error)
    _clear_cookie(response, request, PHONE_COOKIE)
    return response


@app.post("/lookup")
def lookup(request: Request, phone: str = Form("")):
    if not lookup_limiter.allow(client_ip(request)):
        return _render(request, "message.html", status_code=429, title="Slow down", heading="Slow down", message=LOOKUP_LIMIT)
    number = normalize_phone(phone)
    if number is None:
        return _render(request, "lookup.html", status_code=400, title="Lucky Draw History", error=INVALID_NUMBER, phone=phone)
    if _is_homeowner_only(number):
        return _render(request, "lookup.html", status_code=403, title="Sealed records", error=SEALED, phone="")
    response = RedirectResponse("/results", status_code=303)
    _set_cookie(response, request, PHONE_COOKIE, issue_phone_token(number), max_age=PHONE_MAX_AGE)
    return response


@app.post("/lookup/clear")
def clear_lookup(request: Request):
    response = RedirectResponse("/", status_code=303)
    _clear_cookie(response, request, PHONE_COOKIE)
    return response


@app.get("/results", response_class=HTMLResponse)
def results(request: Request, q: str = ""):
    number = read_phone_token(request.cookies.get(PHONE_COOKIE))
    if not number:
        return RedirectResponse("/", status_code=303)
    rows, _updated, last_error, loaded = store.snapshot()
    if not loaded and last_error:
        notice = UNAVAILABLE
        visible: list[dict[str, str]] = []
    elif not loaded:
        notice = LOADING
        visible = []
    else:
        visible = _filter_rows(rows, phone=number, query=q, event="")
        notice = NO_MATCH if not q.strip() and not visible else ""
    return _render(
        request,
        "results.html",
        title="Your wins \u00b7 Lucky Draw History",
        rows=visible,
        query=q,
        notice=notice,
        fields=FIELDS,
        number=number,
        filtered_empty=bool(q.strip()) and not visible and not notice,
    )


@app.get("/admin", response_class=HTMLResponse)
def admin(request: Request, q: str = "", event: str = ""):
    rows, updated, last_error, loaded = store.snapshot()
    options = _event_options(rows)
    visible = _filter_rows(rows, phone=None, query=q, event=event)
    return _render(
        request,
        "admin.html",
        title="Admin \u00b7 Lucky Draw History",
        rows=visible,
        total=len(rows),
        query=q,
        event=event,
        events=options,
        fields=FIELDS,
        updated=format_sgt(updated),
        last_error=last_error,
        loaded=loaded,
    )


@app.post("/admin/refresh")
def admin_refresh(request: Request):
    store.refresh()
    return RedirectResponse("/admin", status_code=303)


@app.exception_handler(404)
async def not_found(request: Request, _exc):
    if request.url.path.startswith("/static"):
        return _harden(PlainTextResponse("Not found", status_code=404))
    return _harden(_render(request, "message.html", status_code=404, title="Not found", heading="Page not found", message="That page is not part of Lucky Draw History."))


@app.exception_handler(405)
async def method_not_allowed(request: Request, _exc):
    return _harden(PlainTextResponse("Method not allowed", status_code=405))


@app.exception_handler(Exception)
async def server_error(request: Request, exc: Exception):
    logger.exception("request failed")
    return _harden(_render(
        request,
        "message.html",
        status_code=500,
        title="Error",
        heading="Something went wrong",
        message="The page could not be loaded. Try again in a moment.",
    ))
