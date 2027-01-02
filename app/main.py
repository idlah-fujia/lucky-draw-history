"""Lucky Draw History. Every page and data route needs a staff sign-in, checked on the server."""

from __future__ import annotations

import hashlib
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.gzip import GZipMiddleware

from app.activity import (
    activity_csv,
    filter_activity,
    list_activity,
    log_activity,
    paginate,
    start_activity_worker,
    stop_activity_worker,
)
from app.admin_session import (
    ADMIN_COOKIE,
    inspect_admin_session,
    issue_admin_session,
    refresh_admin_session,
)
from app.admin_store import (
    active_admin,
    add_admin,
    find_admin,
    is_locked,
    issue_reset_nonce,
    list_public_admins,
    password_matches,
    record_login_failure,
    record_login_success,
    set_admin_active,
    set_password,
)
from app.audit import log_access, log_admin_action
from app.claim_mail import send_email
from app.claim_routes import router as claim_router
from app.claim_token import claim_base_url
from app.id_routes import current_designer, router as id_router
from app.id_session import ID_COOKIE, inspect_id_session, refresh_id_session
from app.identity import normalize_email, owner_emails
from app.passwords import password_problem
from app.reset_token import issue_reset_token, read_reset_token, reset_token_problem
from app.csrf import (
    CSRF_COOKIE,
    csrf_tokens_match,
    fetch_site_allowed,
    new_csrf_token,
    origin_allowed,
    request_is_https,
)
from app.fields import DISPLAY_FIELDS, FIELDS, STORED_KEYS
from app.phones import normalize_phone, phone_tokens
from app.status_import import apply_import, get_preview, preview_csv, preview_import
from app.win_status import (
    NOTE_ADMIN,
    NOTE_DESIGNER,
    STATUS_CHOICE_LABELS,
    STATUS_LABELS,
    WIN_STATUSES,
    StatusError,
    attach_notes,
    attach_status,
    snapshot_from_row,
    status_label,
    upsert_status,
    upsert_win_note,
)
from app.ratelimit import client_ip, login_limiter, lookup_limiter, otp_email_limiter
from app.session import (
    PHONE_COOKIE,
    PHONE_MAX_AGE,
    SESSION_COOKIE,
    configured_viewer_password,
    inspect_session_role,
    issue_phone_token,
    issue_session_token,
    passwords_match,
    read_phone_token,
    refresh_session_token,
    session_role,
)
from app.session_ttl import (
    expiry_notice,
    remaining_cookie_age,
    session_idle_seconds,
    session_max_age_seconds,
)
from app.sheets import ensure_writable_tabs, sheets_configured
from app.store import format_sgt, store

logger = logging.getLogger(__name__)

BASE = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE / "templates"))

NO_MATCH = "No lucky draw records found for this designer number."
SEALED = "Sealed records: this number belongs to a homeowner. Only designer (ID) numbers can be checked here."
INVALID_NUMBER = "Enter an 8-digit phone number. Spaces, dashes, and a leading +65 are fine."
LOOKUP_LIMIT = "Too many lookups. Wait a minute and try again."
LOGIN_LIMIT = "Too many sign-in attempts. Wait a minute and try again."
BAD_PASSWORD = "That email or password is not correct."
NOT_CONFIGURED = "Sign-in is not set up on the server yet. Ask the administrator to set ADMIN_OWNER_EMAILS."
RESET_SENT = "If that account exists, a set-password link is on its way. Check Spam if you do not see it."
SET_PASSWORD_BAD = "This set-password link is not valid. Request a new one from Forgot password."
SET_PASSWORD_EXPIRED = "This set-password link has expired. Request a new one from Forgot password."
SET_PASSWORD_USED = "This set-password link has already been used. Request a new one from Forgot password."
LOADING = "Winner history is still loading. Try again in a moment."
UNAVAILABLE = "Winner history is unavailable right now. Try again shortly."
ADMIN_ONLY = "This page is for administrators."
CSRF_FAILED = "This form expired or was sent from another site. Reload the page and try again."

# Reachable without signing in. None of these return winner data.
PUBLIC_PATHS = {
    "/login",
    "/login/code",
    "/login/admin",
    "/admin/login",
    "/admin/login/code",
    "/login/forgot",
    "/login/set-password",
    "/id/login",
    "/id/login/code",
    "/healthz",
    "/robots.txt",
    "/favicon.ico",
}
# Built-in API docs stay switched off and answer 404 like any unknown path.
DOCS_PATHS = {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}
LOGIN_PATHS = {
    "/login",
    "/login/code",
    "/login/admin",
    "/admin/login",
    "/admin/login/code",
    "/login/forgot",
    "/login/set-password",
    "/id/login",
    "/id/login/code",
}
ADMIN_PATHS = {"/admin", "/admin/", "/admin/refresh"}
STATE_CHANGING = {"POST", "PUT", "PATCH", "DELETE"}
ADMIN_PAGE_SIZE = 100
STATIC_MAX_AGE = 365 * 24 * 60 * 60


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    if not owner_emails() and not configured_viewer_password():
        logger.error("admin sign-in is not configured; history pages stay locked (fail closed)")
    if os.environ.get("SKIP_STARTUP_REFRESH") != "1":
        store.start()
    start_activity_worker()
    if sheets_configured():
        try:
            ensure_writable_tabs()
        except Exception as exc:
            logger.warning("sheet tab check failed (%s)", exc.__class__.__name__)
        try:
            from app.admin_store import refresh_admin_cache

            refresh_admin_cache(force=True)
        except Exception as exc:
            logger.warning("admin cache warmup failed (%s)", exc.__class__.__name__)
    yield
    stop_activity_worker()
    store.stop()


def _static_version() -> str:
    digest = hashlib.sha256()
    static_dir = BASE / "static"
    for name in ("style.css", "favicon.svg", "status-edit.js", "note-edit.js", "js/ui.js", "js/idle.js"):
        path = static_dir / name
        try:
            digest.update(path.read_bytes())
        except OSError:
            digest.update(name.encode("utf-8"))
    return digest.hexdigest()[:12]


STATIC_VERSION = _static_version()

app = FastAPI(title="Lucky Draw History", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=500)
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")
app.include_router(claim_router)
app.include_router(id_router)
templates.env.globals["static_version"] = STATIC_VERSION


def _secure(request: Request) -> bool:
    return request_is_https(request)


def _set_cookie(response, request: Request, name: str, value: str, max_age: int | None = None) -> None:
    # Sign-in cookies last at most 24 hours. The lookup cookie is short-lived so a later
    # visit (or a browser restoring /results) does not reopen the last number.
    if max_age is None:
        max_age = session_max_age_seconds()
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


def _cookie_already_touched(response: Response, name: str) -> bool:
    needle = name.lower() + "="
    for key, value in response.headers.items():
        if key.lower() == "set-cookie" and value.lower().startswith(needle):
            return True
    return False


def _login_with_reason(path: str, next_path: str, reason: str) -> str:
    params = []
    if next_path:
        params.append("next=" + quote(next_path, safe="/"))
    if reason:
        params.append("reason=" + quote(reason, safe=""))
    return path + (("?" + "&".join(params)) if params else "")


def _expire_sessions(request: Request, response: Response) -> Response:
    if getattr(request.state, "session_expiry_handled", False):
        return response
    request.state.session_expiry_handled = True
    admin_reason = getattr(request.state, "admin_expired", "") or ""
    designer_reason = getattr(request.state, "designer_expired", "") or ""
    viewer_reason = getattr(request.state, "viewer_expired", "") or ""
    if admin_reason:
        account = getattr(request.state, "admin_expired_account", {}) or {}
        log_activity(
            actor_type="admin",
            actor_email=account.get("email") or "",
            action="session_expired",
            target=account.get("email") or "",
            result="ok",
            request=request,
            detail=admin_reason,
        )
        _clear_cookie(response, request, ADMIN_COOKIE)
    if designer_reason:
        designer = getattr(request.state, "designer_expired_account", {}) or {}
        log_activity(
            actor_type="designer",
            actor_email=designer.get("email") or "",
            action="session_expired",
            target=designer.get("email") or "",
            result="ok",
            request=request,
            detail=designer_reason,
        )
        _clear_cookie(response, request, ID_COOKIE)
    if viewer_reason:
        log_activity(
            actor_type="admin",
            action="session_expired",
            result="ok",
            request=request,
            detail=viewer_reason,
        )
        _clear_cookie(response, request, SESSION_COOKIE)
    return response


def _touch_sessions(request: Request, response: Response) -> None:
    path = request.scope.get("path", request.url.path)
    if path in {"/logout", "/admin/logout", "/id/logout"}:
        return
    account = _admin_account(request)
    if account and account.get("issued_at") and not _cookie_already_touched(response, ADMIN_COOKIE):
        issued = int(account["issued_at"])
        _set_cookie(
            response,
            request,
            ADMIN_COOKIE,
            refresh_admin_session(account),
            max_age=remaining_cookie_age(issued),
        )
    designer = current_designer(request)
    if designer and designer.get("issued_at") and not _cookie_already_touched(response, ID_COOKIE):
        issued = int(designer["issued_at"])
        _set_cookie(
            response,
            request,
            ID_COOKIE,
            refresh_id_session(designer),
            max_age=remaining_cookie_age(issued),
        )
    if _request_role(request) == "viewer" and not _cookie_already_touched(response, SESSION_COOKIE):
        payload = getattr(request.state, "viewer_session", None) or {}
        if payload.get("issued_at"):
            issued = int(payload["issued_at"])
            _set_cookie(
                response,
                request,
                SESSION_COOKIE,
                refresh_session_token(payload),
                max_age=remaining_cookie_age(issued),
            )


def _expired_redirect(request: Request, path: str) -> Response | None:
    admin_reason = getattr(request.state, "admin_expired", "") or ""
    designer_reason = getattr(request.state, "designer_expired", "") or ""
    viewer_reason = getattr(request.state, "viewer_expired", "") or ""
    if not (admin_reason or designer_reason or viewer_reason):
        return None
    if _admin_account(request) or current_designer(request) or _request_role(request):
        return None
    if _is_designer_path(path) or path in ("/", ""):
        if designer_reason:
            login = "/login"
            reason = designer_reason
        elif admin_reason or viewer_reason:
            login = "/login/admin"
            reason = admin_reason or viewer_reason
        else:
            return None
    elif admin_reason or viewer_reason:
        login = "/login/admin"
        reason = admin_reason or viewer_reason
    elif designer_reason:
        # An expired designer cookie on an admin URL still goes to admin sign-in.
        login = "/login/admin"
        reason = ""
    else:
        return None
    next_path = path if request.method == "GET" and path not in ("/", "") else ""
    if _wants_html_page(request):
        response = RedirectResponse(_login_with_reason(login, next_path, reason), status_code=303)
        return _expire_sessions(request, response)
    response = JSONResponse({"detail": "Unauthorized"}, status_code=401)
    return _expire_sessions(request, response)


def _csrf_token(request: Request) -> str:
    existing = getattr(request.state, "csrf_token", "") or request.cookies.get(CSRF_COOKIE, "")
    if existing:
        request.state.csrf_token = existing
        return existing
    token = new_csrf_token()
    request.state.csrf_token = token
    request.state.csrf_set = True
    return token


def _render(request: Request, name: str, status_code: int = 200, **context):
    context.setdefault("title", "Lucky Draw History")
    context.setdefault("csrf_token", _csrf_token(request))
    context.setdefault("role", _request_role(request) or "")
    account = _admin_account(request) or {}
    context.setdefault("admin_role", account.get("role") or "")
    context.setdefault("claim_layout", False)
    context.setdefault("static_version", STATIC_VERSION)
    context.setdefault("idle_seconds", session_idle_seconds())
    designer = current_designer(request)
    idle_login = "/login" if designer or _is_designer_path(request.scope.get("path", request.url.path)) else "/login/admin"
    context.setdefault("idle_login", idle_login)
    signed_in_page = bool(account) or bool(designer) or (_request_role(request) == "viewer")
    path = request.scope.get("path", request.url.path)
    context.setdefault("idle_watch", signed_in_page and path not in LOGIN_PATHS)
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def _admin_account(request: Request) -> dict[str, str] | None:
    cached = getattr(request.state, "admin_account", None)
    if cached is not None:
        return cached or None
    account, reason = inspect_admin_session(request.cookies.get(ADMIN_COOKIE))
    if reason:
        request.state.admin_expired = reason
        request.state.admin_expired_account = account or {}
        request.state.admin_account = {}
        return None
    if account and account.get("break_glass") != "1":
        live = active_admin(account.get("email", ""))
        if live is None:
            account = None
        elif str(live.get("password_version") or "0") != str(account.get("password_version") or "0"):
            account = None
        else:
            account = {**account, "role": live.get("role") or account.get("role")}
    else:
        account = None
    request.state.admin_account = account or {}
    return account


def _request_role(request: Request) -> str | None:
    cached = getattr(request.state, "role", None)
    if cached is not None:
        return cached or None
    if _admin_account(request):
        request.state.role = "admin"
        return "admin"
    role, reason, payload = inspect_session_role(request.cookies.get(SESSION_COOKIE))
    if reason:
        request.state.viewer_expired = reason
        request.state.role = ""
        return None
    if role == "viewer":
        request.state.role = role
        request.state.viewer_session = payload or {}
        return role
    request.state.role = ""
    return None


def _is_signed_in(request: Request) -> bool:
    return _request_role(request) in ("admin", "viewer")


def _wants_html_page(request: Request) -> bool:
    if request.method not in ("GET", "HEAD"):
        return False
    accept = request.headers.get("accept", "")
    return "text/html" in accept or "application/xhtml+xml" in accept


def _wants_json(request: Request) -> bool:
    return "application/json" in (request.headers.get("accept") or "")


def _is_public(path: str) -> bool:
    if path in PUBLIC_PATHS or path == "/static" or path.startswith("/static/"):
        return True
    return path in {"/id/logout"}


def _is_designer_path(path: str) -> bool:
    return path == "/id" or path.startswith("/id/") or path.startswith("/claim/")


def _is_admin_path(path: str) -> bool:
    if path in LOGIN_PATHS or path == "/admin/logout":
        return False
    return path in ADMIN_PATHS or path.startswith("/admin/")


def _harden(response: Response, request: Request | None = None) -> Response:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'self'"
    )
    path = ""
    if request is not None:
        path = request.scope.get("path", request.url.path)
    if path.startswith("/static/"):
        response.headers["Cache-Control"] = f"public, max-age={STATIC_MAX_AGE}, immutable"
        if "Pragma" in response.headers:
            del response.headers["Pragma"]
    else:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    if request is not None and _secure(request):
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if request is not None and getattr(request.state, "csrf_set", False):
        token = getattr(request.state, "csrf_token", "")
        if token:
            response.set_cookie(
                CSRF_COOKIE,
                token,
                httponly=True,
                secure=_secure(request),
                samesite="lax",
                path="/",
            )
    return response


def _finish(request: Request, response: Response) -> Response:
    if getattr(request.state, "admin_expired", "") or getattr(request.state, "designer_expired", "") or getattr(request.state, "viewer_expired", ""):
        if not (_admin_account(request) or current_designer(request) or _request_role(request)):
            _expire_sessions(request, response)
    else:
        _touch_sessions(request, response)
    hardened = _harden(response, request)
    started = getattr(request.state, "started_at", None)
    duration_ms = 0
    if isinstance(started, float):
        duration_ms = int((time.perf_counter() - started) * 1000)
    log_access(request, hardened.status_code, _request_role(request) or "anonymous", duration_ms=duration_ms)
    return hardened


def _csrf_origin_rejected(request: Request) -> Response | None:
    # Do not read the body here. FastAPI's BaseHTTPMiddleware would hide the
    # form from the route handler if this middleware consumed it.
    if request.method not in STATE_CHANGING:
        return None
    if not fetch_site_allowed(request) or not origin_allowed(request):
        return _csrf_failure_response(request)
    return None


def _csrf_token_rejected(request: Request, csrf_token: str) -> Response | None:
    cookie = request.cookies.get(CSRF_COOKIE, "")
    given = csrf_token or request.headers.get("x-csrf-token", "")
    if not csrf_tokens_match(given, cookie):
        return _csrf_failure_response(request)
    return None


def _csrf_failure_response(request: Request) -> Response:
    if _wants_html_page(request) or "text/html" in request.headers.get("accept", ""):
        return _render(
            request,
            "message.html",
            status_code=403,
            title="Forbidden",
            heading="Could not submit",
            message=CSRF_FAILED,
        )
    return JSONResponse({"detail": "CSRF check failed"}, status_code=403)


def _admin_forbidden(request: Request) -> Response:
    if _wants_html_page(request):
        return _render(
            request,
            "message.html",
            status_code=403,
            title="Forbidden",
            heading="Administrators only",
            message=ADMIN_ONLY,
        )
    return JSONResponse({"detail": "Administrators only"}, status_code=403)


@app.middleware("http")
async def require_sign_in(request: Request, call_next):
    # Runs before routing, so no handler, static file, or error page can send data first.
    path = request.scope.get("path", request.url.path)
    request.state.started_at = time.perf_counter()
    _csrf_token(request)
    if path in DOCS_PATHS:
        return _finish(request, PlainTextResponse("Not found", status_code=404))
    signed_in = _is_signed_in(request)
    designer = current_designer(request)
    if path == "/session/ping":
        if signed_in or designer:
            return _finish(request, Response(status_code=204))
        expired = _expired_redirect(request, path)
        if expired is not None:
            return _finish(request, expired)
        return _finish(request, JSONResponse({"detail": "Unauthorized"}, status_code=401))
    if not _is_public(path):
        expired = _expired_redirect(request, path)
        if expired is not None and not signed_in and not designer:
            return _finish(request, expired)
    if _is_designer_path(path) and not _is_public(path):
        if designer:
            rejected = _csrf_origin_rejected(request)
            if rejected is not None:
                return _finish(request, rejected)
            response = await call_next(request)
            return _finish(request, response)
        if _wants_html_page(request):
            target = "/login"
            if request.method == "GET":
                target = "/login?next=" + quote(path, safe="/")
            return _finish(request, RedirectResponse(target, status_code=303))
        return _finish(request, JSONResponse({"detail": "Unauthorized"}, status_code=401))
    if _is_public(path) or signed_in:
        if signed_in and _request_role(request) == "viewer" and _is_admin_path(path):
            return _finish(request, _admin_forbidden(request))
        rejected = _csrf_origin_rejected(request)
        if rejected is not None:
            return _finish(request, rejected)
        response = await call_next(request)
        return _finish(request, response)
    if designer and _wants_html_page(request):
        return _finish(request, RedirectResponse("/id", status_code=303))
    if not owner_emails() and not configured_viewer_password():
        if _wants_html_page(request):
            target = "/login" if path in ("/", "") else "/login/admin"
            return _finish(request, RedirectResponse(target, status_code=303))
        return _finish(request, JSONResponse({"detail": "Sign-in is not configured"}, status_code=503))
    if _wants_html_page(request):
        if path in ("/", ""):
            return _finish(request, RedirectResponse("/login", status_code=303))
        target = "/login/admin"
        if request.method == "GET":
            target = "/login/admin?next=" + quote(path, safe="/")
        return _finish(request, RedirectResponse(target, status_code=303))
    return _finish(request, JSONResponse({"detail": "Unauthorized"}, status_code=401))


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


def _admin_page_query(query: str, event: str, status: str, page: int) -> str:
    params = {}
    if query:
        params["q"] = query
    if event:
        params["event"] = event
    if status:
        params["status"] = status
    if page > 1:
        params["page"] = str(page)
    return urlencode(params)


def _paginate_rows(rows: list[dict[str, str]], page: int, size: int = ADMIN_PAGE_SIZE) -> tuple[list[dict[str, str]], int, int]:
    total = len(rows)
    pages = max(1, (total + size - 1) // size) if total else 1
    current = min(max(page, 1), pages)
    start = (current - 1) * size
    return rows[start : start + size], current, pages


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
        item = {key: row.get(key, "") for key in STORED_KEYS}
        item["status"] = row.get("status", "")
        item["status_label"] = row.get("status_label", "")
        chosen.append(item)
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


def _login_role(password: str) -> str | None:
    viewer_password = configured_viewer_password()
    if viewer_password and passwords_match(password, viewer_password):
        return "viewer"
    return None


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(status_code=204)


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    return "User-agent: *\nDisallow: /\n"


def _login_page(request: Request, *, status_code: int = 200, error: str = "", notice: str = "", next: str = ""):
    return _render(
        request,
        "admin_login.html",
        status_code=status_code,
        title="Sign in \u00b7 Lucky Draw History",
        error=error,
        notice=notice,
        next=_safe_next(next) if next else "",
    )


def _sign_in_ready() -> bool:
    return bool(owner_emails()) or bool(configured_viewer_password())


def _send_set_password_email(email: str, token: str) -> None:
    link = f"{claim_base_url()}/login/set-password?token={token}"
    body = "\n".join(
        [
            "Use this link to set your IDLah admin password. It expires in 24 hours and works once.",
            "",
            link,
            "",
            "If you did not expect this email, you can ignore it.",
            "If you do not see this message in your inbox, check Spam.",
        ]
    )
    send_email(to=[email], subject="Set your IDLah admin password", body=body)


def _issue_and_send_reset(email: str) -> None:
    nonce = issue_reset_nonce(email)
    token = issue_reset_token(email=email, nonce=nonce)
    _send_set_password_email(email, token)


def _admin_login_success(request: Request, account: dict[str, str], next: str):
    destination = _safe_next(next)
    response = RedirectResponse(destination, status_code=303)
    _set_cookie(
        response,
        request,
        ADMIN_COOKIE,
        issue_admin_session(
            email=account["email"],
            role=account.get("role") or "admin",
            password_version=account.get("password_version") or "0",
        ),
        max_age=session_max_age_seconds(),
    )
    request.state.role = "admin"
    log_admin_action("admin_login", account.get("role") or "admin")
    log_activity(
        actor_type="admin",
        actor_email=account["email"],
        action="admin_login",
        target=account["email"],
        result="ok",
        request=request,
    )
    return response


def _moved_login(request: Request, target: str) -> RedirectResponse:
    query = request.url.query
    location = target + (("?" + query) if query else "")
    status = 301 if request.method in ("GET", "HEAD") else 307
    return RedirectResponse(location, status_code=status)


@app.get("/login/admin", response_class=HTMLResponse)
@app.get("/admin/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "", reason: str = ""):
    notice = expiry_notice(reason)
    if notice:
        response = _login_page(request, error="" if _sign_in_ready() else NOT_CONFIGURED, notice=notice, next=next)
        _clear_cookie(response, request, ADMIN_COOKIE)
        _clear_cookie(response, request, SESSION_COOKIE)
        return response
    if _is_signed_in(request):
        return RedirectResponse(_safe_next(next), status_code=303)
    error = "" if _sign_in_ready() else NOT_CONFIGURED
    expired = getattr(request.state, "admin_expired", "") or getattr(request.state, "viewer_expired", "")
    if expired:
        response = _login_page(request, error=error, notice=expiry_notice(expired), next=next)
        return _expire_sessions(request, response)
    return _login_page(request, error=error, next=next)


@app.post("/login/admin")
@app.post("/admin/login")
def login(
    request: Request,
    password: str = Form(""),
    email: str = Form(""),
    next: str = Form(""),
    csrf_token: str = Form(""),
):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    if not email.strip():
        if not login_limiter.allow(client_ip(request)):
            log_activity(actor_type="admin", action="admin_login", result="blocked", request=request, detail="rate limited")
            return _login_page(request, status_code=429, error=LOGIN_LIMIT, next=next)
        if not _sign_in_ready():
            return _login_page(request, status_code=503, error=NOT_CONFIGURED, next=next)
        role = _login_role(password)
        if role == "viewer":
            destination = _safe_next(next)
            if _is_admin_path(destination):
                destination = "/"
            response = RedirectResponse(destination, status_code=303)
            _set_cookie(response, request, SESSION_COOKIE, issue_session_token(role))
            request.state.role = role
            log_admin_action("viewer_login", "viewer")
            return response
        log_activity(actor_type="admin", action="admin_login", result="failed", request=request, detail="password-only rejected")
        return _login_page(request, status_code=401, error=BAD_PASSWORD, next=next)
    email_n = normalize_email(email)
    if not login_limiter.allow(client_ip(request)) or not otp_email_limiter.allow(email_n or "blank"):
        log_activity(actor_type="admin", actor_email=email_n, action="admin_login", result="blocked", request=request, detail="rate limited")
        return _login_page(request, status_code=429, error=LOGIN_LIMIT, next=next)
    account = find_admin(email_n) if email_n else None
    live = active_admin(email_n) if email_n else None
    if live and is_locked(live):
        log_activity(actor_type="admin", actor_email=email_n, action="admin_lockout", target=email_n, result="blocked", request=request)
        return _login_page(request, status_code=401, error=BAD_PASSWORD, next=next)
    if live is None or not password_matches(live, password):
        locked = None
        if account is not None:
            try:
                locked = record_login_failure(email_n)
            except Exception:
                locked = None
        if locked and locked.get("just_locked") == "yes":
            log_activity(actor_type="admin", actor_email=email_n, action="admin_lockout", target=email_n, result="blocked", request=request)
        else:
            log_activity(actor_type="admin", actor_email=email_n, action="admin_login", target=email_n, result="failed", request=request)
        return _login_page(request, status_code=401, error=BAD_PASSWORD, next=next)
    try:
        record_login_success(email_n)
        live = active_admin(email_n) or live
    except Exception:
        pass
    return _admin_login_success(request, live, next)


@app.api_route("/admin/login/code", methods=["GET", "HEAD", "POST"])
def admin_code_redirect(request: Request):
    return _moved_login(request, "/login/admin")


@app.get("/login/forgot", response_class=HTMLResponse)
def forgot_form(request: Request):
    return _render(request, "admin_forgot.html", title="Forgot password", error="", notice="")


@app.post("/login/forgot")
def forgot_password(request: Request, email: str = Form(""), csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    email_n = normalize_email(email)
    if not login_limiter.allow(client_ip(request)) or not otp_email_limiter.allow(email_n or "blank"):
        return _render(request, "admin_forgot.html", status_code=429, title="Forgot password", error=LOGIN_LIMIT, notice="")
    live = active_admin(email_n) if email_n else None
    if live is not None:
        try:
            _issue_and_send_reset(email_n)
            log_activity(actor_type="admin", actor_email=email_n, action="password_reset", target=email_n, result="ok", request=request, detail="reset requested")
        except Exception as exc:
            logger.warning("password reset email failed (%s)", exc.__class__.__name__)
    return _render(request, "admin_forgot.html", title="Forgot password", error="", notice=RESET_SENT)


@app.get("/login/set-password", response_class=HTMLResponse)
def set_password_form(request: Request, token: str = ""):
    problem = reset_token_problem(token)
    payload = read_reset_token(token)
    live = active_admin(payload["email"]) if payload else None
    if problem or payload is None or live is None or live.get("reset_nonce") != payload.get("nonce"):
        if problem == "expired":
            error = SET_PASSWORD_EXPIRED
        elif payload and live is not None and live.get("reset_nonce") != payload.get("nonce"):
            error = SET_PASSWORD_USED
        else:
            error = SET_PASSWORD_BAD
        return _render(request, "admin_set_password.html", title="Set password", error=error, token="")
    return _render(request, "admin_set_password.html", title="Set password", error="", token=token)


@app.post("/login/set-password")
def set_password_submit(
    request: Request,
    token: str = Form(""),
    password: str = Form(""),
    confirm: str = Form(""),
    csrf_token: str = Form(""),
):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    token_problem = reset_token_problem(token)
    payload = read_reset_token(token)
    live = active_admin(payload["email"]) if payload else None
    if token_problem or payload is None or live is None or live.get("reset_nonce") != payload.get("nonce"):
        log_activity(actor_type="admin", actor_email=(payload or {}).get("email", ""), action="password_set", result="failed", request=request)
        if token_problem == "expired":
            error = SET_PASSWORD_EXPIRED
        elif payload and live is not None and live.get("reset_nonce") != payload.get("nonce"):
            error = SET_PASSWORD_USED
        else:
            error = SET_PASSWORD_BAD
        return _render(request, "admin_set_password.html", status_code=400, title="Set password", error=error, token="")
    problem = password_problem(password, confirm)
    if problem:
        return _render(request, "admin_set_password.html", status_code=400, title="Set password", error=problem, token=token)
    try:
        updated = set_password(live["email"], password)
    except ValueError as exc:
        return _render(request, "admin_set_password.html", status_code=400, title="Set password", error=str(exc), token=token)
    log_activity(actor_type="admin", actor_email=live["email"], action="password_set", target=live["email"], result="ok", request=request)
    return _admin_login_success(request, updated, "/admin")


@app.post("/logout")
@app.post("/admin/logout")
def logout(request: Request, csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    account = _admin_account(request) or {}
    log_activity(
        actor_type="admin",
        actor_email=account.get("email") or "",
        action="sign_out",
        result="ok",
        request=request,
    )
    response = RedirectResponse("/login/admin", status_code=303)
    _clear_cookie(response, request, SESSION_COOKIE)
    _clear_cookie(response, request, ADMIN_COOKIE)
    _clear_cookie(response, request, PHONE_COOKIE)
    return response


@app.get("/", response_class=HTMLResponse)
def lookup_form(request: Request, error: str = ""):
    # Always show the blank form on the bare site, even if a lookup cookie is still set.
    response = _render(request, "lookup.html", title="Lucky Draw History", error=error)
    _clear_cookie(response, request, PHONE_COOKIE)
    return response


@app.post("/lookup")
def lookup(request: Request, phone: str = Form(""), csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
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
def clear_lookup(request: Request, csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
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
        visible = attach_status(_filter_rows(rows, phone=number, query=q, event=""))
        notice = NO_MATCH if not q.strip() and not visible else ""
    return _render(
        request,
        "results.html",
        title="Your wins \u00b7 Lucky Draw History",
        rows=visible,
        query=q,
        notice=notice,
        fields=DISPLAY_FIELDS,
        number=number,
        filtered_empty=bool(q.strip()) and not visible and not notice,
        can_edit_status=False,
    )


@app.get("/admin", response_class=HTMLResponse)
def admin(request: Request, q: str = "", event: str = "", status: str = "", page: int = 1):
    rows, updated, last_error, loaded = store.snapshot()
    options = _event_options(rows)
    visible = attach_notes(attach_status(_filter_rows(rows, phone=None, query=q, event=event)), include_admin=True)
    wanted = (status or "").strip().lower()
    if wanted:
        visible = [row for row in visible if row.get("status") == wanted]
    page_rows, current, pages = _paginate_rows(visible, page)
    return _render(
        request,
        "admin.html",
        title="Admin \u00b7 Lucky Draw History",
        rows=page_rows,
        matched=len(visible),
        total=len(rows),
        query=q,
        event=event,
        status=wanted,
        events=options,
        fields=DISPLAY_FIELDS,
        updated=format_sgt(updated),
        last_error=last_error,
        loaded=loaded,
        page=current,
        pages=pages,
        page_query=_admin_page_query(q, event, wanted, 0),
        refreshing=store.refreshing,
        can_edit_status=True,
        show_win_notes=True,
        status_choices=[(key, STATUS_CHOICE_LABELS[key]) for key in WIN_STATUSES],
        status_legend=[(key, STATUS_LABELS[key]) for key in WIN_STATUSES],
    )


def _admin_actor(request: Request) -> str:
    account = _admin_account(request) or {}
    return account.get("email") or "admin"


def _find_win(win_id: str) -> dict[str, str] | None:
    rows, _updated, _err, _loaded = store.snapshot()
    wanted = (win_id or "").strip()
    for row in rows:
        if row.get("win_id") == wanted:
            return row
    return None


@app.post("/admin/status")
def admin_status(
    request: Request,
    win_id: str = Form(""),
    status: str = Form(""),
    csrf_token: str = Form(""),
    q: str = Form(""),
    event: str = Form(""),
    status_filter: str = Form(""),
):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    wants_json = _wants_json(request)
    win = _find_win(win_id)
    if win is None:
        if wants_json:
            return JSONResponse({"ok": False, "detail": "That win is not on the current list."}, status_code=404)
        return _render(
            request,
            "message.html",
            status_code=404,
            title="Not found",
            heading="Win not found",
            message="That win is not on the current list.",
        )
    current = attach_status([win])[0]
    old_label = current.get("status_label") or status_label(current.get("status", ""))
    try:
        _old, new = upsert_status(
            win_id=win_id,
            status=status,
            source="admin",
            updated_by=_admin_actor(request),
            snapshot=snapshot_from_row(win),
        )
    except StatusError as exc:
        if wants_json:
            return JSONResponse({"ok": False, "detail": str(exc)}, status_code=exc.status_code)
        return _render(
            request,
            "message.html",
            status_code=exc.status_code,
            title="Status",
            heading="Could not save status",
            message=str(exc),
        )
    log_activity(
        actor_type="admin",
        actor_email=_admin_actor(request),
        action="win_status",
        target=win_id,
        result="ok",
        request=request,
        detail=f"{STATUS_CHOICE_LABELS.get(current.get('status', ''), old_label)} -> {STATUS_CHOICE_LABELS.get(new, status_label(new))}",
    )
    if wants_json:
        return JSONResponse(
            {
                "ok": True,
                "win_id": win_id,
                "status": new,
                "status_label": status_label(new),
                "old": current.get("status") or "unclaimed",
                "old_label": old_label,
            }
        )
    target = "/admin"
    params = []
    if q:
        params.append("q=" + quote(q))
    if event:
        params.append("event=" + quote(event))
    if status_filter:
        params.append("status=" + quote(status_filter))
    if params:
        target += "?" + "&".join(params)
    return RedirectResponse(target, status_code=303)


def _admin_list_redirect(q: str, event: str, status_filter: str) -> RedirectResponse:
    target = "/admin"
    params = []
    if q:
        params.append("q=" + quote(q))
    if event:
        params.append("event=" + quote(event))
    if status_filter:
        params.append("status=" + quote(status_filter))
    if params:
        target += "?" + "&".join(params)
    return RedirectResponse(target, status_code=303)


@app.post("/admin/note")
def admin_note(
    request: Request,
    win_id: str = Form(""),
    kind: str = Form(""),
    note: str = Form(""),
    csrf_token: str = Form(""),
    q: str = Form(""),
    event: str = Form(""),
    status_filter: str = Form(""),
):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    wants_json = _wants_json(request)
    wanted_kind = (kind or "").strip()
    if wanted_kind not in {NOTE_DESIGNER, NOTE_ADMIN}:
        if wants_json:
            return JSONResponse({"ok": False, "detail": "That note could not be saved."}, status_code=400)
        return _render(
            request,
            "message.html",
            status_code=400,
            title="Note",
            heading="Could not save note",
            message="That note could not be saved.",
        )
    win = _find_win(win_id)
    if win is None:
        if wants_json:
            return JSONResponse({"ok": False, "detail": "That win is not on the current list."}, status_code=404)
        return _render(
            request,
            "message.html",
            status_code=404,
            title="Not found",
            heading="Win not found",
            message="That win is not on the current list.",
        )
    try:
        saved = upsert_win_note(
            win_id=win_id,
            kind=wanted_kind,
            note=note,
            updated_by=_admin_actor(request),
            snapshot=snapshot_from_row(win),
        )
    except StatusError as exc:
        if wants_json:
            return JSONResponse({"ok": False, "detail": str(exc)}, status_code=exc.status_code)
        return _render(
            request,
            "message.html",
            status_code=exc.status_code,
            title="Note",
            heading="Could not save note",
            message=str(exc),
        )
    label = "designer note" if wanted_kind == NOTE_DESIGNER else "admin note"
    log_activity(
        actor_type="admin",
        actor_email=_admin_actor(request),
        action="win_note",
        target=win_id,
        result="ok",
        request=request,
        detail=f"{label} {'cleared' if not saved.get('note') else 'saved'}",
    )
    if wants_json:
        payload = {
            "ok": True,
            "kind": wanted_kind,
            "note": saved.get("note", ""),
            "updated_by": saved.get("updated_by", ""),
            "updated_label": saved.get("updated_label", ""),
        }
        return JSONResponse(payload)
    return _admin_list_redirect(q, event, status_filter)


def _import_page(request: Request, *, status_code: int = 200, error: str = "", preview: dict | None = None, notice: str = ""):
    return _render(
        request,
        "admin_status_import.html",
        status_code=status_code,
        title="Status import · Admin",
        error=error,
        notice=notice,
        preview=preview,
    )


@app.get("/admin/status-import", response_class=HTMLResponse)
def admin_status_import(request: Request):
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    return _import_page(request)


@app.post("/admin/status-import", response_class=HTMLResponse)
async def admin_status_import_preview(request: Request, csrf_token: str = Form(""), csv_file: UploadFile = File(None)):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    if csv_file is None:
        return _import_page(request, status_code=400, error="Choose a CSV export of the redemption form.")
    payload = await csv_file.read()
    if not payload:
        return _import_page(request, status_code=400, error="The uploaded file was empty.")
    rows, _updated, _err, loaded = store.snapshot()
    if not loaded:
        return _import_page(request, status_code=503, error="Winner history is not loaded yet.")
    try:
        preview = preview_import(payload, rows)
    except ValueError as exc:
        return _import_page(request, status_code=400, error=str(exc))
    except Exception:
        logger.exception("status import preview failed")
        return _import_page(request, status_code=400, error="The CSV could not be read.")
    return _import_page(request, preview=preview)


@app.get("/admin/status-import/preview.csv")
def admin_status_import_csv(request: Request, token: str = ""):
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    preview = get_preview(token)
    if preview is None:
        return _import_page(request, status_code=400, error="This preview expired. Upload the CSV again.")
    return Response(
        content=preview_csv(preview),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="status-import-preview.csv"'},
    )


@app.post("/admin/status-import/apply")
async def admin_status_import_apply(request: Request):
    form = await request.form()
    rejected = _csrf_token_rejected(request, str(form.get("csrf_token") or ""))
    if rejected is not None:
        return rejected
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    token = str(form.get("token") or "")
    preview = get_preview(token)
    if preview is None:
        return _import_page(request, status_code=400, error="This preview expired. Upload the CSV again.")
    accepted = {str(value) for value in form.getlist("accept")}
    chosen = {}
    for row in preview["rows"]:
        line = str(row.get("line", ""))
        picked = str(form.get(f"win_{line}") or "")
        if picked:
            chosen[line] = picked
    try:
        result = apply_import(token, accepted_lines=accepted, chosen_wins=chosen, actor=_admin_actor(request))
    except ValueError as exc:
        return _import_page(request, status_code=400, error=str(exc), preview=preview)
    except StatusError as exc:
        return _import_page(request, status_code=exc.status_code, error=str(exc), preview=preview)
    for change in result.get("changes") or []:
        log_activity(
            actor_type="admin",
            actor_email=_admin_actor(request),
            action="win_status_import",
            target=change.get("win_id", ""),
            result="ok",
            request=request,
            detail=f"{status_label(change.get('old', ''))} -> {status_label(change.get('new', ''))}",
        )
    notice = (
        f"Wrote {result['written']} status "
        + ("row" if result["written"] == 1 else "rows")
        + f". Skipped {result['skipped']}. Unchanged {result['unchanged']}."
    )
    return _import_page(request, notice=notice, preview=preview)


def _require_admin_account(request: Request):
    if _request_role(request) != "admin" or not _admin_account(request):
        return _admin_forbidden(request)
    return None


def _accounts_page(request: Request, *, status_code: int = 200, error: str = "", notice: str = ""):
    return _render(
        request,
        "admin_accounts.html",
        status_code=status_code,
        title="Accounts · Admin",
        rows=list_public_admins(),
        error=error,
        notice=notice,
    )


@app.get("/admin/admins")
def admin_admins_redirect():
    return RedirectResponse("/admin/accounts", status_code=303)


@app.get("/admin/accounts", response_class=HTMLResponse)
def admin_accounts(request: Request):
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    return _accounts_page(request)


@app.post("/admin/accounts")
def admin_accounts_add(request: Request, email: str = Form(""), name: str = Form(""), csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    account = _admin_account(request) or {}
    try:
        created = add_admin(email=email, name=name, role="admin", created_by=account.get("email") or "admin")
        _issue_and_send_reset(created["email"])
        log_admin_action("account_created", account.get("role") or "admin")
        log_activity(
            actor_type="admin",
            actor_email=account.get("email") or "",
            action="account_created",
            target=created["email"],
            result="ok",
            request=request,
        )
    except ValueError as exc:
        return _accounts_page(request, status_code=400, error=str(exc))
    except Exception as exc:
        logger.warning("account create mail failed (%s)", exc.__class__.__name__)
        return _accounts_page(request, notice="Account created. The set-password email could not be sent.")
    return RedirectResponse("/admin/accounts", status_code=303)


@app.post("/admin/accounts/disable")
def admin_accounts_disable(request: Request, email: str = Form(""), csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    account = _admin_account(request) or {}
    try:
        set_admin_active(email, False)
        log_activity(actor_type="admin", actor_email=account.get("email") or "", action="account_disabled", target=normalize_email(email), result="ok", request=request)
    except ValueError as exc:
        log_activity(actor_type="admin", actor_email=account.get("email") or "", action="account_disabled", target=normalize_email(email), result="failed", request=request)
        return _accounts_page(request, status_code=400, error=str(exc))
    return RedirectResponse("/admin/accounts", status_code=303)


@app.post("/admin/accounts/enable")
def admin_accounts_enable(request: Request, email: str = Form(""), csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    account = _admin_account(request) or {}
    try:
        set_admin_active(email, True)
        log_activity(actor_type="admin", actor_email=account.get("email") or "", action="account_enabled", target=normalize_email(email), result="ok", request=request)
    except ValueError as exc:
        return _accounts_page(request, status_code=400, error=str(exc))
    return RedirectResponse("/admin/accounts", status_code=303)


@app.post("/admin/accounts/reset")
def admin_accounts_reset(request: Request, email: str = Form(""), csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    account = _admin_account(request) or {}
    live = active_admin(email)
    if live is None:
        return _accounts_page(request, status_code=400, error="That account cannot receive a reset link.")
    try:
        _issue_and_send_reset(live["email"])
        log_activity(actor_type="admin", actor_email=account.get("email") or "", action="password_reset", target=live["email"], result="ok", request=request, detail="reset sent")
    except Exception as exc:
        logger.warning("account reset mail failed (%s)", exc.__class__.__name__)
        return _accounts_page(request, status_code=503, error="The reset email could not be sent.")
    return RedirectResponse("/admin/accounts", status_code=303)


@app.get("/admin/account", response_class=HTMLResponse)
def admin_account_page(request: Request):
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    account = _admin_account(request) or {}
    return _render(
        request,
        "admin_account.html",
        title="Your account · Admin",
        account_email=account.get("email") or "",
        error="",
        notice="",
    )


@app.post("/admin/account/password")
def admin_account_password(
    request: Request,
    current: str = Form(""),
    password: str = Form(""),
    confirm: str = Form(""),
    csrf_token: str = Form(""),
):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    account = _admin_account(request) or {}
    live = active_admin(account.get("email") or "")
    if live is None or not password_matches(live, current):
        log_activity(actor_type="admin", actor_email=account.get("email") or "", action="password_changed", result="failed", request=request)
        return _render(request, "admin_account.html", status_code=401, title="Your account · Admin", account_email=account.get("email") or "", error=BAD_PASSWORD, notice="")
    problem = password_problem(password, confirm)
    if problem:
        return _render(request, "admin_account.html", status_code=400, title="Your account · Admin", account_email=account.get("email") or "", error=problem, notice="")
    updated = set_password(live["email"], password)
    log_activity(actor_type="admin", actor_email=live["email"], action="password_changed", target=live["email"], result="ok", request=request)
    response = RedirectResponse("/admin/account", status_code=303)
    _set_cookie(
        response,
        request,
        ADMIN_COOKIE,
        issue_admin_session(email=updated["email"], role=updated.get("role") or "admin", password_version=updated.get("password_version") or "0"),
        max_age=session_max_age_seconds(),
    )
    return response


def _activity_filters(actor_email: str, actor_type: str, action: str, date_from: str, date_to: str) -> dict[str, str]:
    return {
        "actor_email": actor_email,
        "actor_type": actor_type,
        "action": action,
        "date_from": date_from,
        "date_to": date_to,
    }


def _activity_query(filters: dict[str, str]) -> str:
    from urllib.parse import urlencode

    return urlencode({key: value for key, value in filters.items() if value})


@app.get("/admin/activity", response_class=HTMLResponse)
def admin_activity(
    request: Request,
    actor_email: str = "",
    actor_type: str = "",
    action: str = "",
    date_from: str = "",
    date_to: str = "",
    page: int = 1,
):
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    filters = _activity_filters(actor_email, actor_type, action, date_from, date_to)
    try:
        rows = filter_activity(list_activity(), **filters)
        error = ""
    except Exception:
        rows, error = [], "Activity could not be loaded right now."
    visible, current, pages = paginate(rows, page)
    query = _activity_query(filters)
    return _render(
        request,
        "admin_activity.html",
        title="Activity · Admin",
        rows=visible,
        total=len(rows),
        page=current,
        pages=pages,
        error=error,
        page_query=query,
        export_query=query,
        **filters,
    )


@app.get("/admin/activity.csv")
def admin_activity_csv(
    request: Request,
    actor_email: str = "",
    actor_type: str = "",
    action: str = "",
    date_from: str = "",
    date_to: str = "",
):
    blocked = _require_admin_account(request)
    if blocked is not None:
        return blocked
    filters = _activity_filters(actor_email, actor_type, action, date_from, date_to)
    rows = filter_activity(list_activity(), **filters)
    return Response(
        content=activity_csv(rows),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="activity.csv"'},
    )


@app.post("/admin/refresh")
def admin_refresh(request: Request, csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    # Keep serving the last snapshot. The pull runs in the background so this
    # click and later page loads do not wait on Sheets or Supabase.
    store.refresh_in_background()
    return RedirectResponse("/admin", status_code=303)


@app.exception_handler(404)
async def not_found(request: Request, _exc):
    if request.url.path.startswith("/static"):
        return PlainTextResponse("Not found", status_code=404)
    return _render(request, "message.html", status_code=404, title="Not found", heading="Page not found", message="That page is not part of Lucky Draw History.")


@app.exception_handler(405)
async def method_not_allowed(request: Request, _exc):
    return PlainTextResponse("Method not allowed", status_code=405)


@app.exception_handler(Exception)
async def server_error(request: Request, exc: Exception):
    logger.exception("request failed")
    return _render(
        request,
        "message.html",
        status_code=500,
        title="Error",
        heading="Something went wrong",
        message="The page could not be loaded. Try again in a moment.",
    )
