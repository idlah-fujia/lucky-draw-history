"""Public designer claim pages and admin claim management."""

from __future__ import annotations

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.activity import log_activity
from app.claim_storage import proof_store
from app.claim_terms import load_terms
from app.claim_token import claims_available, normalize_claim_key, verify_claim_token


def normalize_draft_code(value: str | None) -> str:
    return normalize_claim_key(value or "")
from app.claims import (
    DRAFT_COOKIE,
    DRAFT_MAX_AGE,
    ClaimError,
    admin_claims,
    clean_address,
    issue_draft,
    load_claimable,
    new_draft,
    proof_keys,
    read_draft,
    set_claim_status,
    status_view,
    store_proofs,
    submit_claim,
)
from app.claim_sheet import claim_by_id, find_entry_by_code
from app.claims import history_row, resolve_claim_key
from app.claim_token import is_win_id
from app.id_routes import current_designer, designer_owns, designer_owns_row
from app.ratelimit import claim_ip_limiter, claim_token_limiter, client_ip

router = APIRouter()

UNAVAILABLE = "Prize claims are not available yet."
INVALID = "This claim link is not valid for a prize claim."
RATE_LIMIT = "Too many claim attempts. Wait a minute and try again."


def _helpers():
    from app import main as main_app

    return main_app


def _page(request: Request, name: str, status_code: int = 200, **context):
    main_app = _helpers()
    context.setdefault("claim_layout", True)
    return main_app._render(request, name, status_code=status_code, **context)


def _unavailable(request: Request, message: str = UNAVAILABLE, status_code: int = 503):
    return _page(
        request,
        "claim_message.html",
        status_code=status_code,
        title="Prize claim",
        heading="Prize claim",
        message=message,
    )


def _token_code(token: str) -> str | None:
    if not claims_available():
        return None
    return verify_claim_token(token)


def _claim_access(request: Request, token: str):
    designer = current_designer(request)
    if not designer:
        return None, RedirectResponse("/id/login?next=/claim/" + token, status_code=303)
    payload = _token_code(token)
    if not payload:
        if not claims_available():
            return None, _unavailable(request)
        return None, _unavailable(request, INVALID, 404)
    try:
        code = resolve_claim_key(payload)
    except Exception:
        code = payload
    owned = False
    try:
        if is_win_id(code):
            row = history_row(code)
            owned = bool(row) and designer_owns_row(row, designer)
        else:
            entry = find_entry_by_code(code)
            owned = bool(entry) and designer_owns(entry, designer)
            if not owned:
                row = history_row(payload) if is_win_id(payload) else None
                owned = bool(row) and designer_owns_row(row, designer)
    except Exception:
        owned = False
    if not owned:
        # Submitted claims can still be opened from the stored claim row.
        try:
            from app.claim_sheet import claim_by_code
            from app.phones import phone_tokens

            existing = claim_by_code(code)
        except Exception:
            existing = None
        if not existing or designer.get("phone") not in phone_tokens(existing.get("designer_phone", "")):
            return None, _unavailable(request, INVALID, 404)
    return code, None


def _limited(request: Request, token: str) -> bool:
    ip_ok = claim_ip_limiter.allow(client_ip(request))
    token_ok = claim_token_limiter.allow(token)
    return not (ip_ok and token_ok)


def _draft_for(request: Request, code: str) -> dict | None:
    draft = read_draft(request.cookies.get(DRAFT_COOKIE))
    if not draft or normalize_draft_code(draft.get("code")) != normalize_draft_code(code):
        return None
    return draft


def _set_draft(response: Response, request: Request, draft: dict) -> None:
    main_app = _helpers()
    main_app._set_cookie(response, request, DRAFT_COOKIE, issue_draft(draft), max_age=DRAFT_MAX_AGE)


def _clear_draft(response: Response, request: Request) -> None:
    _helpers()._clear_cookie(response, request, DRAFT_COOKIE)


@router.get("/claim/{token}", response_class=HTMLResponse)
def claim_home(request: Request, token: str):
    code, blocked = _claim_access(request, token)
    if blocked is not None:
        return blocked
    try:
        win, existing = load_claimable(code)
    except ClaimError as exc:
        return _unavailable(request, str(exc), exc.status_code)
    designer = current_designer(request) or {}
    log_activity(
        actor_type="designer",
        actor_email=designer.get("email", ""),
        action="claim_viewed",
        target=code,
        result="ok",
        request=request,
    )
    if existing and existing.get("status") != "reopened":
        return _page(
            request,
            "claim_status.html",
            title="Claim status · Prize claim",
            win=win,
            claim=status_view(existing),
            token=token,
        )
    return _page(
        request,
        "claim_start.html",
        title="Prize claim",
        win=win,
        token=token,
    )


@router.post("/claim/{token}/start")
def claim_start(request: Request, token: str, csrf_token: str = Form("")):
    main_app = _helpers()
    rejected = main_app._csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    if _limited(request, token):
        return _unavailable(request, RATE_LIMIT, 429)
    code, blocked = _claim_access(request, token)
    if blocked is not None:
        return blocked
    try:
        _win, existing = load_claimable(code)
    except ClaimError as exc:
        return _unavailable(request, str(exc), exc.status_code)
    if existing and existing.get("status") != "reopened":
        return RedirectResponse(f"/claim/{token}", status_code=303)
    designer = current_designer(request) or {}
    log_activity(
        actor_type="designer",
        actor_email=designer.get("email", ""),
        action="claim_started",
        target=code,
        result="ok",
        request=request,
    )
    response = RedirectResponse(f"/claim/{token}/details", status_code=303)
    _set_draft(response, request, new_draft(code))
    return response


@router.get("/claim/{token}/details", response_class=HTMLResponse)
def claim_details(request: Request, token: str, error: str = ""):
    code, blocked = _claim_access(request, token)
    if blocked is not None:
        return blocked
    try:
        win, existing = load_claimable(code)
    except ClaimError as exc:
        return _unavailable(request, str(exc), exc.status_code)
    if existing and existing.get("status") != "reopened":
        return RedirectResponse(f"/claim/{token}", status_code=303)
    draft = _draft_for(request, code)
    if not draft:
        return RedirectResponse(f"/claim/{token}", status_code=303)
    return _page(
        request,
        "claim_details.html",
        title="Claim details · Prize claim",
        win=win,
        token=token,
        address=draft.get("address") or "",
        proofs=draft.get("proofs") or [],
        error=error,
    )


@router.post("/claim/{token}/details")
async def claim_details_save(
    request: Request,
    token: str,
    csrf_token: str = Form(""),
    delivery_address: str = Form(""),
    proof: list[UploadFile] = File(default=[]),
):
    main_app = _helpers()
    rejected = main_app._csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    if _limited(request, token):
        return _unavailable(request, RATE_LIMIT, 429)
    code, blocked = _claim_access(request, token)
    if blocked is not None:
        return blocked
    try:
        win, existing = load_claimable(code)
    except ClaimError as exc:
        return _unavailable(request, str(exc), exc.status_code)
    if existing and existing.get("status") != "reopened":
        return RedirectResponse(f"/claim/{token}", status_code=303)
    draft = _draft_for(request, code) or new_draft(code)
    try:
        address = clean_address(delivery_address)
        uploads: list[tuple[str, bytes]] = []
        for item in proof:
            data = await item.read()
            if data:
                uploads.append((item.filename or "proof", data))
        if uploads:
            proofs = store_proofs(uploads)
        else:
            proofs = list(draft.get("proofs") or [])
        if not proofs:
            raise ClaimError("Upload at least one photo or PDF of the deposit or contract.")
    except ClaimError as exc:
        return _page(
            request,
            "claim_details.html",
            status_code=exc.status_code,
            title="Claim details · Prize claim",
            win=win,
            token=token,
            address=delivery_address,
            proofs=draft.get("proofs") or [],
            error=str(exc),
        )
    draft["address"] = address
    draft["proofs"] = proofs
    response = RedirectResponse(f"/claim/{token}/review", status_code=303)
    _set_draft(response, request, draft)
    return response


@router.get("/claim/{token}/review", response_class=HTMLResponse)
def claim_review(request: Request, token: str, error: str = ""):
    code, blocked = _claim_access(request, token)
    if blocked is not None:
        return blocked
    try:
        win, existing = load_claimable(code)
    except ClaimError as exc:
        return _unavailable(request, str(exc), exc.status_code)
    if existing and existing.get("status") != "reopened":
        return RedirectResponse(f"/claim/{token}", status_code=303)
    draft = _draft_for(request, code)
    if not draft or not draft.get("address") or not draft.get("proofs"):
        return RedirectResponse(f"/claim/{token}/details", status_code=303)
    return _page(
        request,
        "claim_review.html",
        title="Confirm claim · Prize claim",
        win=win,
        token=token,
        address=draft.get("address"),
        proofs=draft.get("proofs") or [],
        terms=load_terms(),
        error=error,
    )


@router.post("/claim/{token}/submit")
def claim_submit(
    request: Request,
    token: str,
    csrf_token: str = Form(""),
    declaration: str = Form(""),
    terms_ack: str = Form(""),
):
    main_app = _helpers()
    rejected = main_app._csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    if _limited(request, token):
        return _unavailable(request, RATE_LIMIT, 429)
    code, blocked = _claim_access(request, token)
    if blocked is not None:
        return blocked
    draft = _draft_for(request, code)
    if not draft:
        return RedirectResponse(f"/claim/{token}", status_code=303)
    try:
        record = submit_claim(
            spin_code=code,
            draft=draft,
            declaration=declaration == "yes",
            terms=terms_ack == "yes",
            status_url=str(request.base_url).rstrip("/") + f"/claim/{token}",
        )
        designer = current_designer(request) or {}
        log_activity(
            actor_type="designer",
            actor_email=designer.get("email", ""),
            action="claim_submitted",
            target=record.get("claim_id") or code,
            result="ok",
            request=request,
        )
    except ClaimError as exc:
        if exc.status_code == 409:
            return RedirectResponse(f"/claim/{token}", status_code=303)
        try:
            win, _existing = load_claimable(code)
        except ClaimError as inner:
            return _unavailable(request, str(inner), inner.status_code)
        return _page(
            request,
            "claim_review.html",
            status_code=exc.status_code,
            title="Confirm claim · Prize claim",
            win=win,
            token=token,
            address=draft.get("address"),
            proofs=draft.get("proofs") or [],
            terms=load_terms(),
            error=str(exc),
        )
    response = RedirectResponse(f"/claim/{token}/done", status_code=303)
    _clear_draft(response, request)
    return response


@router.get("/claim/{token}/done", response_class=HTMLResponse)
def claim_done(request: Request, token: str):
    code, blocked = _claim_access(request, token)
    if blocked is not None:
        return blocked
    try:
        win, existing = load_claimable(code)
    except ClaimError as exc:
        return _unavailable(request, str(exc), exc.status_code)
    if not existing or existing.get("status") == "reopened":
        return RedirectResponse(f"/claim/{token}", status_code=303)
    return _page(
        request,
        "claim_done.html",
        title="Claim received · Prize claim",
        win=win,
        claim=status_view(existing),
        token=token,
    )


def _require_admin(request: Request):
    main_app = _helpers()
    if main_app._request_role(request) != "admin":
        return main_app._admin_forbidden(request)
    return None


@router.get("/admin/claims", response_class=HTMLResponse)
def admin_claim_list(request: Request, q: str = "", status: str = "", event: str = ""):
    blocked = _require_admin(request)
    if blocked is not None:
        return blocked
    try:
        rows = admin_claims(query=q, status=status, event=event)
        events = sorted({row.get("event", "") for row in admin_claims() if row.get("event")})
        error = ""
    except Exception:
        rows, events, error = [], [], "Claims could not be loaded right now."
    return _page(
        request,
        "admin_claims.html",
        title="Prize claims · Admin",
        rows=rows,
        query=q,
        status=status,
        event=event,
        events=events,
        error=error,
    )


@router.get("/admin/claims/{claim_id}", response_class=HTMLResponse)
def admin_claim_detail(request: Request, claim_id: str):
    blocked = _require_admin(request)
    if blocked is not None:
        return blocked
    claim = claim_by_id(claim_id)
    if claim is None:
        return _page(
            request,
            "message.html",
            status_code=404,
            title="Not found",
            heading="Claim not found",
            message="That claim is not in the list.",
        )
    view = status_view(claim)
    return _page(
        request,
        "admin_claim.html",
        title="Prize claim · Admin",
        claim=view,
        proofs=proof_keys(view),
    )


@router.get("/admin/claims/{claim_id}/proof/{index}")
def admin_claim_proof(request: Request, claim_id: str, index: int):
    blocked = _require_admin(request)
    if blocked is not None:
        return blocked
    claim = claim_by_id(claim_id)
    if claim is None:
        return Response(status_code=404)
    keys = proof_keys(claim)
    if index < 0 or index >= len(keys):
        return Response(status_code=404)
    stored = proof_store().read(keys[index])
    if stored is None:
        return Response(status_code=404)
    account_email = ""
    try:
        account_email = (_helpers()._admin_account(request) or {}).get("email") or ""
    except Exception:
        account_email = ""
    log_activity(
        actor_type="admin",
        actor_email=account_email,
        action="proof_download",
        target=claim_id,
        result="ok",
        request=request,
    )
    data, content_type = stored
    filename = f"proof-{index + 1}"
    return Response(
        content=data,
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/admin/claims/{claim_id}/status")
def admin_claim_status(request: Request, claim_id: str, csrf_token: str = Form(""), status: str = Form("")):
    main_app = _helpers()
    rejected = main_app._csrf_token_rejected(request, csrf_token)
    if rejected is not None:
        return rejected
    blocked = _require_admin(request)
    if blocked is not None:
        return blocked
    try:
        set_claim_status(claim_id, status, role="admin")
        action = {"in_progress": "claim_in_progress", "delivered": "claim_delivered", "reopened": "claim_reopen"}.get(status, "claim_status")
        account_email = (_helpers()._admin_account(request) or {}).get("email") or ""
        log_activity(
            actor_type="admin",
            actor_email=account_email,
            action=action,
            target=claim_id,
            result="ok",
            request=request,
        )
    except ClaimError as exc:
        return _page(
            request,
            "message.html",
            status_code=exc.status_code,
            title="Claim update",
            heading="Could not update claim",
            message=str(exc),
        )
    return RedirectResponse(f"/admin/claims/{claim_id}", status_code=303)
