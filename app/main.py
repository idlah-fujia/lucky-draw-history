"""Lucky Draw History. Every page and data route needs a staff sign-in, checked on the server."""

from __future__ import annotations

import logging
import mimetypes
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.admin_session import ADMIN_COOKIE, ADMIN_MAX_AGE, issue_admin_session, read_admin_session
from app.admin_store import active_admin, add_admin, list_admins, remove_admin, set_admin_active, set_admin_role
from app.audit import log_access, log_admin_action
from app.claim_mail import send_email
from app.claim_routes import router as claim_router
from app.id_routes import current_designer, router as id_router
from app.id_session import ID_COOKIE
from app.identity import break_glass_enabled, normalize_email, owner_emails
from app.otp import CODE_SENT, OTP_COOKIE, check_otp, issue_otp
from app.csrf import (
    CSRF_COOKIE,
    csrf_tokens_match,
    fetch_site_allowed,
    new_csrf_token,
    origin_allowed,
    request_is_https,
)
from app.fields import FIELDS
from app.phones import normalize_phone, phone_tokens
from app.ratelimit import client_ip, login_limiter, lookup_limiter, otp_email_limiter, otp_ip_limiter
from app.session import (
    PHONE_COOKIE,
    PHONE_MAX_AGE,
    SESSION_COOKIE,
    configured_password,
    configured_viewer_password,
    issue_phone_token,
    issue_session_token,
    passwords_match,
    read_phone_token,
    session_role,
)
from app.store import format_sgt, store

logger = logging.getLogger(__name__)

mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("image/png", ".png")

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
ADMIN_ONLY = "This page is for administrators."
CSRF_FAILED = "This form expired or was sent from another site. Reload the page and try again."

# Reachable without signing in. None of these return winner data.
PUBLIC_PATHS = {
    "/login",
    "/admin/login",
    "/login/code",
    "/admin/login/code",
    "/id/login",
    "/id/login/code",
    "/healthz",
    "/robots.txt",
    "/favicon.ico",
}
# Built-in API docs stay switched off and answer 404 like any unknown path.
DOCS_PATHS = {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}
LOGIN_PATHS = {"/login", "/admin/login", "/login/code", "/admin/login/code", "/id/login", "/id/login/code"}
ADMIN_PATHS = {"/admin", "/admin/", "/admin/refresh"}
STATE_CHANGING = {"POST", "PUT", "PATCH", "DELETE"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    if not configured_password() and not owner_emails():
        logger.error("admin sign-in is not configured; history pages stay locked (fail closed)")
    if os.environ.get("SKIP_STARTUP_REFRESH") != "1":
        store.start()
    yield
    store.stop()


app = FastAPI(title="Lucky Draw History", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")
app.include_router(claim_router)
app.include_router(id_router)


def _secure(request: Request) -> bool:
    return request_is_https(request)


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
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def _admin_account(request: Request) -> dict[str, str] | None:
    cached = getattr(request.state, "admin_account", None)
    if cached is not None:
        return cached or None
    account = read_admin_session(request.cookies.get(ADMIN_COOKIE))
    if account and account.get("break_glass") != "1":
        live = active_admin(account.get("email", ""))
        if live is None:
            account = None
        else:
            account = {**account, "role": live.get("role") or account.get("role")}
    elif configured_password() and session_role(request.cookies.get(SESSION_COOKIE)) == "admin":
        account = {"email": "break-glass", "role": "owner", "break_glass": "1"}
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
    if configured_password():
        role = session_role(request.cookies.get(SESSION_COOKIE))
        if role:
            request.state.role = role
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
        "default-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'self'"
    )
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
    hardened = _harden(response, request)
    log_access(request, hardened.status_code, _request_role(request) or "anonymous")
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
    _csrf_token(request)
    if path in DOCS_PATHS:
        return _finish(request, PlainTextResponse("Not found", status_code=404))
    signed_in = _is_signed_in(request)
    designer = current_designer(request)
    if _is_designer_path(path) and not _is_public(path):
        if designer:
            rejected = _csrf_origin_rejected(request)
            if rejected is not None:
                return _finish(request, rejected)
            response = await call_next(request)
            return _finish(request, response)
        if _wants_html_page(request):
            target = "/id/login"
            if request.method == "GET":
                target = "/id/login?next=" + quote(path, safe="/")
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
    if not configured_password() and not owner_emails():
        if _wants_html_page(request):
            return _finish(request, RedirectResponse("/login", status_code=303))
        return _finish(request, JSONResponse({"detail": "Sign-in is not configured"}, status_code=503))
    if _wants_html_page(request):
        target = "/login"
        if path not in ("/", "") and request.method == "GET":
            target = "/login?next=" + quote(path, safe="/")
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


def _login_role(password: str) -> str | None:
    admin_password = configured_password()
    if passwords_match(password, admin_password):
        return "admin"
    viewer_password = configured_viewer_password()
    if viewer_password and passwords_match(password, viewer_password):
        return "viewer"
    return None


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(BASE / "static" / "brand" / "favicon-32.png", media_type="image/png")


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    return "User-agent: *\nDisallow: /\n"


@app.get("/login", response_class=HTMLResponse)
@app.get("/admin/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = ""):
    if _is_signed_in(request):
        return RedirectResponse(_safe_next(next), status_code=303)
    ready = break_glass_enabled() or bool(owner_emails())
    error = "" if ready else NOT_CONFIGURED
    return _render(
        request,
        "admin_login.html",
        title="Sign in \u00b7 Lucky Draw History",
        error=error,
        notice="",
        break_glass=break_glass_enabled(),
        next=_safe_next(next) if next else "",
    )


@app.post("/login")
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
            return _render(request, "admin_login.html", status_code=429, title="Sign in \u00b7 Lucky Draw History", error=LOGIN_LIMIT, notice="", break_glass=break_glass_enabled(), next=next)
        if not break_glass_enabled():
            return _render(request, "admin_login.html", status_code=503, title="Sign in \u00b7 Lucky Draw History", error=NOT_CONFIGURED, notice="", break_glass=False, next=next)
        role = _login_role(password)
        if role is None:
            return _render(request, "admin_login.html", status_code=401, title="Sign in \u00b7 Lucky Draw History", error=BAD_PASSWORD, notice="", break_glass=True, next=next)
        destination = _safe_next(next)
        if role == "viewer" and _is_admin_path(destination):
            destination = "/"
        response = RedirectResponse(destination, status_code=303)
        _set_cookie(response, request, SESSION_COOKIE, issue_session_token(role))
        request.state.role = role
        log_admin_action("break_glass_login", "owner" if role == "admin" else role)
        return response
    if not otp_ip_limiter.allow(client_ip(request)) or not otp_email_limiter.allow(normalize_email(email) or "blank"):
        return _render(request, "admin_login.html", status_code=429, title="Sign in \u00b7 Lucky Draw History", error=LOGIN_LIMIT, notice="", break_glass=break_glass_enabled(), next=next)
    email_n = normalize_email(email)
    matched = active_admin(email_n) if email_n else None
    cookie, code = issue_otp(purpose="admin", email=email_n, send=bool(matched))
    if matched and code:
        send_email(to=[email_n], subject="Your IDLah admin sign-in code", body=f"Your sign-in code is {code}. It expires in 10 minutes.")
        dev = os.environ.get("OTP_DEV_FILE", "").strip()
        if dev:
            from pathlib import Path
            Path(dev).write_text(code, encoding="utf-8")
    response = _render(request, "admin_code.html", title="Enter sign-in code", notice=CODE_SENT, error="", next=_safe_next(next) if next else "")
    _set_cookie(response, request, OTP_COOKIE, cookie, max_age=10 * 60)
    return response


@app.get("/login/code", response_class=HTMLResponse)
@app.get("/admin/login/code", response_class=HTMLResponse)
def admin_code_form(request: Request, next: str = ""):
    return _render(request, "admin_code.html", title="Enter sign-in code", notice=CODE_SENT, error="", next=_safe_next(next) if next else "")


@app.post("/login/code")
@app.post("/admin/login/code")
def admin_code(request: Request, code: str = Form(""), next: str = Form(""), csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    payload, error, updated = check_otp(request.cookies.get(OTP_COOKIE), code, purpose="admin")
    if error or payload is None:
        response = _render(request, "admin_code.html", status_code=401, title="Enter sign-in code", notice=CODE_SENT, error=error or "That code is not valid.", next=next)
        if updated:
            _set_cookie(response, request, OTP_COOKIE, updated, max_age=10 * 60)
        return response
    account = active_admin(payload.get("email", ""))
    if account is None:
        return _render(request, "admin_code.html", status_code=401, title="Enter sign-in code", notice=CODE_SENT, error="That code is not valid.", next=next)
    destination = _safe_next(next)
    response = RedirectResponse(destination, status_code=303)
    _set_cookie(
        response,
        request,
        ADMIN_COOKIE,
        issue_admin_session(email=account["email"], role=account.get("role") or "admin"),
        max_age=ADMIN_MAX_AGE,
    )
    _clear_cookie(response, request, OTP_COOKIE)
    request.state.role = "admin"
    log_admin_action("admin_login", account.get("role") or "admin")
    return response


@app.post("/logout")
@app.post("/admin/logout")
def logout(request: Request, csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    response = RedirectResponse("/login", status_code=303)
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


def _require_owner(request: Request):
    account = _admin_account(request)
    if not account or account.get("role") != "owner":
        return _admin_forbidden(request)
    return None


@app.get("/admin/admins", response_class=HTMLResponse)
def admin_admins(request: Request, error: str = ""):
    blocked = _require_owner(request)
    if blocked is not None:
        return blocked
    return _render(request, "admin_admins.html", title="Admins · Admin", rows=list_admins(), error=error)


@app.post("/admin/admins")
def admin_admins_add(request: Request, email: str = Form(""), name: str = Form(""), role: str = Form("admin"), csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    blocked = _require_owner(request)
    if blocked is not None:
        return blocked
    account = _admin_account(request) or {}
    try:
        add_admin(email=email, name=name, role=role, created_by=account.get("email") or "owner")
        log_admin_action("admin_add", account.get("role") or "owner")
    except ValueError as exc:
        return _render(request, "admin_admins.html", status_code=400, title="Admins · Admin", rows=list_admins(), error=str(exc))
    return RedirectResponse("/admin/admins", status_code=303)


@app.post("/admin/admins/role")
def admin_admins_role(request: Request, email: str = Form(""), role: str = Form(""), csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    blocked = _require_owner(request)
    if blocked is not None:
        return blocked
    try:
        set_admin_role(email, role)
        log_admin_action("admin_role", "owner")
    except ValueError as exc:
        return _render(request, "admin_admins.html", status_code=400, title="Admins · Admin", rows=list_admins(), error=str(exc))
    return RedirectResponse("/admin/admins", status_code=303)


@app.post("/admin/admins/deactivate")
def admin_admins_deactivate(request: Request, email: str = Form(""), csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    blocked = _require_owner(request)
    if blocked is not None:
        return blocked
    try:
        set_admin_active(email, False)
        log_admin_action("admin_deactivate", "owner")
    except ValueError as exc:
        return _render(request, "admin_admins.html", status_code=400, title="Admins · Admin", rows=list_admins(), error=str(exc))
    return RedirectResponse("/admin/admins", status_code=303)


@app.post("/admin/admins/activate")
def admin_admins_activate(request: Request, email: str = Form(""), csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    blocked = _require_owner(request)
    if blocked is not None:
        return blocked
    try:
        set_admin_active(email, True)
        log_admin_action("admin_activate", "owner")
    except ValueError as exc:
        return _render(request, "admin_admins.html", status_code=400, title="Admins · Admin", rows=list_admins(), error=str(exc))
    return RedirectResponse("/admin/admins", status_code=303)


@app.post("/admin/admins/remove")
def admin_admins_remove(request: Request, email: str = Form(""), csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    blocked = _require_owner(request)
    if blocked is not None:
        return blocked
    try:
        remove_admin(email)
        log_admin_action("admin_remove", "owner")
    except ValueError as exc:
        return _render(request, "admin_admins.html", status_code=400, title="Admins · Admin", rows=list_admins(), error=str(exc))
    return RedirectResponse("/admin/admins", status_code=303)


@app.post("/admin/refresh")
def admin_refresh(request: Request, csrf_token: str = Form("")):
    rejected = _csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    store.refresh()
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
