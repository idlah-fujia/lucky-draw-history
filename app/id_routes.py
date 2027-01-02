"""Designer sign-in and the designer dashboard."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.activity import log_activity
from app.claim_mail import send_email
from app.claim_sheet import claims_by_code, find_designer, find_entry_by_id, list_entries
from app.claim_token import claims_available, issue_claim_token, normalize_claim_key, normalize_spin_code
from app.claims import public_win, resolve_claim_key
from app.phones import phone_tokens
from app.store import store
from app.win_status import (
    NOTE_DESIGNER,
    STATUS_UNCLAIMED,
    STATUS_VOID,
    StatusError,
    attach_notes,
    attach_status,
    snapshot_from_row,
    upsert_win_note,
)
from app.identity import mask_phone, normalize_designer_phone, normalize_email
from app.id_session import ID_COOKIE, inspect_id_session, issue_id_session
from app.session_ttl import expiry_notice, session_max_age_seconds
from app.otp import CODE_SENT, OTP_COOKIE, check_otp, issue_otp
from app.ratelimit import (
    client_ip,
    note_designer_limiter,
    note_ip_limiter,
    otp_email_limiter,
    otp_ip_limiter,
    otp_phone_limiter,
)

router = APIRouter()


def _helpers():
    from app import main as main_app

    return main_app


def _page(request: Request, name: str, status_code: int = 200, **context):
    context.setdefault("claim_layout", True)
    return _helpers()._render(request, name, status_code=status_code, **context)


def current_designer(request: Request) -> dict[str, str] | None:
    cached = getattr(request.state, "designer", None)
    if cached is not None:
        return cached or None
    designer, reason = inspect_id_session(request.cookies.get(ID_COOKIE))
    if reason:
        request.state.designer_expired = reason
        request.state.designer_expired_account = designer or {}
        request.state.designer = {}
        return None
    request.state.designer = designer or {}
    return designer


def _safe_next(value: str) -> str:
    value = (value or "").strip()
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/id"
    if value.startswith("/id") or value.startswith("/claim/"):
        return value
    return "/id"


def _maybe_dev_code(code: str) -> None:
    path = os.environ.get("OTP_DEV_FILE", "").strip()
    if path and code:
        Path(path).write_text(code, encoding="utf-8")


def _send_code(email: str, code: str) -> None:
    send_email(
        to=[email],
        subject="Your IDLah sign-in code",
        body=f"Your sign-in code is {code}. It expires in 10 minutes.",
    )
    _maybe_dev_code(code)


def _moved(request: Request, target: str) -> RedirectResponse:
    query = request.url.query
    location = target + (("?" + query) if query else "")
    status = 301 if request.method in ("GET", "HEAD") else 307
    return RedirectResponse(location, status_code=status)


@router.api_route("/id/login", methods=["GET", "HEAD", "POST"])
def old_id_login(request: Request):
    return _moved(request, "/login")


@router.api_route("/id/login/code", methods=["GET", "HEAD", "POST"])
def old_id_login_code(request: Request):
    return _moved(request, "/login/code")


@router.get("/login", response_class=HTMLResponse)
def id_login_form(request: Request, next: str = "", reason: str = ""):
    main_app = _helpers()
    notice = expiry_notice(reason)
    if notice:
        response = _page(
            request,
            "id_login.html",
            title="Designer sign in",
            next=_safe_next(next) if next else "",
            error="",
            notice=notice,
        )
        main_app._clear_cookie(response, request, ID_COOKIE)
        return response
    if current_designer(request):
        return RedirectResponse(_safe_next(next), status_code=303)
    expired = getattr(request.state, "designer_expired", "") or ""
    response = _page(
        request,
        "id_login.html",
        title="Designer sign in",
        next=_safe_next(next) if next else "",
        error="",
        notice=expiry_notice(expired),
    )
    if expired:
        return main_app._expire_sessions(request, response)
    return response


@router.post("/login")
def id_login(request: Request, email: str = Form(""), phone: str = Form(""), next: str = Form(""), csrf_token: str = Form("")):
    main_app = _helpers()
    rejected = main_app._csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    email_n = normalize_email(email)
    phone_n = normalize_designer_phone(phone) or ""
    allowed = (
        otp_ip_limiter.allow(client_ip(request))
        and otp_email_limiter.allow(email_n or "blank")
        and otp_phone_limiter.allow(phone_n or "blank")
    )
    matched = None
    if allowed and email_n and phone_n:
        try:
            matched = find_designer(email_n, phone_n)
        except Exception:
            matched = None
    cookie, code = issue_otp(purpose="id", email=email_n, phone=phone_n, send=bool(matched) and allowed)
    if matched and allowed and code:
        _send_code(email_n, code)
    log_activity(
        actor_type="designer",
        actor_email=email_n,
        action="designer_code_request",
        target=mask_phone(phone_n) if phone_n else "",
        result="blocked" if not allowed else ("ok" if matched else "failed"),
        request=request,
        detail=mask_phone(phone_n) if phone_n else "",
    )
    response = _page(
        request,
        "id_code.html",
        title="Enter sign-in code",
        next=_safe_next(next) if next else "",
        notice=CODE_SENT,
        error="" if allowed else "Too many sign-in attempts. Wait a minute and try again.",
    )
    main_app._set_cookie(response, request, OTP_COOKIE, cookie, max_age=10 * 60)
    return response


@router.get("/login/code", response_class=HTMLResponse)
def id_code_form(request: Request, next: str = ""):
    return _page(request, "id_code.html", title="Enter sign-in code", next=_safe_next(next) if next else "", notice=CODE_SENT, error="")


@router.post("/login/code")
def id_code(request: Request, code: str = Form(""), next: str = Form(""), csrf_token: str = Form("")):
    main_app = _helpers()
    rejected = main_app._csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    payload, error, updated = check_otp(request.cookies.get(OTP_COOKIE), code, purpose="id")
    if error or payload is None:
        log_activity(
            actor_type="designer",
            action="designer_login",
            result="failed",
            request=request,
        )
        response = _page(
            request,
            "id_code.html",
            status_code=401,
            title="Enter sign-in code",
            next=_safe_next(next) if next else "",
            notice=CODE_SENT,
            error=error or "That code is not valid. Request a new one.",
        )
        if updated:
            main_app._set_cookie(response, request, OTP_COOKIE, updated, max_age=10 * 60)
        return response
    response = RedirectResponse(_safe_next(next), status_code=303)
    main_app._set_cookie(
        response,
        request,
        ID_COOKIE,
        issue_id_session(payload["email"], payload["phone"]),
        max_age=session_max_age_seconds(),
    )
    main_app._clear_cookie(response, request, OTP_COOKIE)
    request.state.designer = {"email": payload["email"], "phone": payload["phone"]}
    log_activity(
        actor_type="designer",
        actor_email=payload["email"],
        action="designer_login",
        target=mask_phone(payload.get("phone", "")),
        result="ok",
        request=request,
        detail=mask_phone(payload.get("phone", "")),
    )
    return response


@router.post("/id/logout")
def id_logout(request: Request, csrf_token: str = Form("")):
    main_app = _helpers()
    rejected = main_app._csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    designer = current_designer(request) or {}
    log_activity(
        actor_type="designer",
        actor_email=designer.get("email", ""),
        action="sign_out",
        result="ok",
        request=request,
    )
    response = RedirectResponse("/login", status_code=303)
    main_app._clear_cookie(response, request, ID_COOKIE)
    return response


def designer_owns(entry: dict[str, str], designer: dict[str, str]) -> bool:
    phone = designer.get("phone") or ""
    if not phone:
        return False
    if phone in phone_tokens(entry.get("designer_phone", "") or entry.get("id_number", "")):
        return True
    return normalize_designer_phone(entry.get("designer_phone") or entry.get("id_number") or "") == phone


def designer_owns_row(row: dict[str, str], designer: dict[str, str]) -> bool:
    phone = designer.get("phone") or ""
    return bool(phone) and phone in phone_tokens(row.get("id_number", ""))


def _claim_url_for_row(row: dict[str, str], status: str) -> str:
    if status in {STATUS_VOID} or status != STATUS_UNCLAIMED:
        return ""
    if not claims_available():
        return ""
    win_id = row.get("win_id", "")
    payload = win_id
    if win_id.startswith("spin:"):
        try:
            entry = find_entry_by_id(win_id.split(":", 1)[1])
        except Exception:
            entry = None
        code = normalize_spin_code((entry or {}).get("code", ""))
        if code:
            payload = code
    try:
        return "/claim/" + issue_claim_token(payload)
    except ValueError:
        return ""


@router.get("/id", response_class=HTMLResponse)
def id_dashboard(request: Request):
    designer = current_designer(request)
    if not designer:
        return RedirectResponse("/login?next=/id", status_code=303)
    snapshot, _updated, _err, _loaded = store.snapshot()
    owned = [row for row in snapshot if designer_owns_row(row, designer)]
    # Keep spin-only wins visible even if the history snapshot has not picked them up yet.
    seen = {row.get("win_id", "") for row in owned}
    try:
        entries = list_entries()
    except Exception:
        entries = []
    try:
        claims = claims_by_code()
    except Exception:
        claims = {}
    extra: list[dict[str, str]] = []
    for entry in entries:
        if not designer_owns(entry, designer):
            continue
        win_id = f"spin:{entry.get('id') or ''}"
        if win_id in seen:
            continue
        win = public_win(entry)
        extra.append(
            {
                "event": win.get("event", ""),
                "id_firm": win.get("id_company", ""),
                "designer_name": win.get("designer_name", ""),
                "id_number": entry.get("designer_phone", ""),
                "homeowner": win.get("homeowner_name", ""),
                "homeowner_number": entry.get("homeowner_phone", ""),
                "item_won": win.get("prize_label", ""),
                "prize_value": "",
                "win_id": win_id,
            }
        )
    rows = []
    for row in attach_notes(attach_status([*owned, *extra]), include_admin=False):
        status = row.get("status") or STATUS_UNCLAIMED
        claim_key = resolve_claim_key(row.get("win_id", ""))
        claim = claims.get(normalize_claim_key(claim_key)) or claims.get(normalize_claim_key(row.get("win_id", "")))
        claim_url = _claim_url_for_row(row, status)
        if not claim_url and status != STATUS_VOID and claims_available():
            try:
                claim_url = "/claim/" + issue_claim_token(claim_key or row.get("win_id", ""))
            except ValueError:
                claim_url = ""
        spin_date = ""
        if (row.get("win_id") or "").startswith("spin:"):
            try:
                entry = find_entry_by_id(row.get("win_id", "").split(":", 1)[1])
            except Exception:
                entry = None
            if entry:
                spin_date = (entry.get("spun_at") or "")[:10] or entry.get("event_date", "")
        updated_by = row.get("designer_note_updated_by") or ""
        if updated_by and updated_by == (designer.get("email") or ""):
            note_by_label = "you"
        elif updated_by:
            note_by_label = "IDLah"
        else:
            note_by_label = ""
        public = {
            **row,
            "homeowner_name": row.get("homeowner") or row.get("homeowner_name") or "",
            "homeowner_phone": mask_phone(row.get("homeowner_number", "")),
            "prize": row.get("item_won") or row.get("prize") or "",
            "spin_date": spin_date,
            "claim_url": claim_url,
            "can_claim": bool(claim_url) and status == STATUS_UNCLAIMED,
            "designer_note_by_label": note_by_label,
        }
        public.pop("admin_note", None)
        public.pop("admin_note_updated_at", None)
        public.pop("admin_note_updated_by", None)
        public.pop("admin_note_updated_label", None)
        rows.append(public)
    return _page(
        request,
        "id_dashboard.html",
        title="Your wins",
        rows=rows,
        designer_email=designer.get("email", ""),
    )


def _owned_win(designer: dict[str, str], win_id: str) -> dict[str, str] | None:
    wanted = (win_id or "").strip()
    if not wanted:
        return None
    snapshot, _updated, _err, _loaded = store.snapshot()
    for row in snapshot:
        if row.get("win_id") == wanted and designer_owns_row(row, designer):
            return row
    if wanted.startswith("spin:"):
        try:
            entry = find_entry_by_id(wanted.split(":", 1)[1])
        except Exception:
            entry = None
        if entry and designer_owns(entry, designer):
            return {
                "event": entry.get("event_name", ""),
                "id_firm": entry.get("id_company", ""),
                "designer_name": entry.get("designer_name", ""),
                "id_number": entry.get("designer_phone", ""),
                "homeowner": entry.get("homeowner_name", ""),
                "homeowner_number": entry.get("homeowner_phone", ""),
                "item_won": entry.get("prize_label", ""),
                "prize_value": "",
                "win_id": wanted,
            }
    return None


@router.post("/id/note")
def id_note(
    request: Request,
    win_id: str = Form(""),
    note: str = Form(""),
    csrf_token: str = Form(""),
    kind: str = Form(""),
):
    main_app = _helpers()
    rejected = main_app._csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    designer = current_designer(request)
    wants_json = main_app._wants_json(request)
    if not designer:
        if wants_json:
            return JSONResponse({"ok": False, "detail": "Unauthorized"}, status_code=401)
        return RedirectResponse("/login?next=/id", status_code=303)
    if (kind or "").strip() and (kind or "").strip() != NOTE_DESIGNER:
        log_activity(
            actor_type="designer",
            actor_email=designer.get("email", ""),
            action="win_note",
            target=win_id,
            result="blocked",
            request=request,
            detail="designer note refused",
        )
        if wants_json:
            return JSONResponse({"ok": False, "detail": "That note could not be saved."}, status_code=403)
        return _page(
            request,
            "message.html",
            status_code=403,
            title="Note",
            heading="Could not save note",
            message="That note could not be saved.",
        )
    allowed = note_ip_limiter.allow(client_ip(request)) and note_designer_limiter.allow(
        designer.get("phone") or designer.get("email") or "blank"
    )
    if not allowed:
        log_activity(
            actor_type="designer",
            actor_email=designer.get("email", ""),
            action="win_note",
            target=win_id,
            result="blocked",
            request=request,
            detail="rate limited",
        )
        if wants_json:
            return JSONResponse({"ok": False, "detail": "Too many note saves. Wait a minute and try again."}, status_code=429)
        return _page(
            request,
            "message.html",
            status_code=429,
            title="Note",
            heading="Could not save note",
            message="Too many note saves. Wait a minute and try again.",
        )
    win = _owned_win(designer, win_id)
    if win is None:
        log_activity(
            actor_type="designer",
            actor_email=designer.get("email", ""),
            action="win_note",
            target=win_id,
            result="blocked",
            request=request,
            detail="not this designer's win",
        )
        if wants_json:
            return JSONResponse({"ok": False, "detail": "That win is not on your list."}, status_code=403)
        return _page(
            request,
            "message.html",
            status_code=403,
            title="Note",
            heading="Could not save note",
            message="That win is not on your list.",
        )
    try:
        saved = upsert_win_note(
            win_id=win_id,
            kind=NOTE_DESIGNER,
            note=note,
            updated_by=designer.get("email", ""),
            snapshot=snapshot_from_row(win),
        )
    except StatusError as exc:
        if wants_json:
            return JSONResponse({"ok": False, "detail": str(exc)}, status_code=exc.status_code)
        return _page(
            request,
            "message.html",
            status_code=exc.status_code,
            title="Note",
            heading="Could not save note",
            message=str(exc),
        )
    log_activity(
        actor_type="designer",
        actor_email=designer.get("email", ""),
        action="win_note",
        target=win_id,
        result="ok",
        request=request,
        detail="designer note saved" if saved.get("note") else "designer note cleared",
    )
    if wants_json:
        return JSONResponse(
            {
                "ok": True,
                "kind": NOTE_DESIGNER,
                "note": saved.get("note", ""),
                "updated_by": "you",
                "updated_label": saved.get("updated_label", ""),
            }
        )
    return RedirectResponse("/id", status_code=303)
