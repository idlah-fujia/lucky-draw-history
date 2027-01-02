"""Signed designer session cookie, scoped to one email and phone."""

from __future__ import annotations

from app.session import _sign, _unsign
from app import session_ttl

ID_COOKIE = "ldh_id"


def issue_id_session(
    email: str,
    phone: str,
    *,
    issued_at: int | None = None,
    last_activity: int | None = None,
) -> str:
    stamp = session_ttl.now()
    issued = int(issued_at if issued_at is not None else stamp)
    seen = int(last_activity if last_activity is not None else stamp)
    body = f"id:{email}:{phone}:{issued}:{seen}".encode("utf-8")
    return _sign(body)


def inspect_id_session(token: str | None) -> tuple[dict[str, str] | None, str]:
    raw = _unsign(token or "")
    if raw is None:
        return None, ""
    try:
        parts = raw.decode("utf-8").split(":")
    except UnicodeDecodeError:
        return None, ""
    if len(parts) == 4:
        kind, email, phone, _expiry = parts
        if kind != "id" or "@" not in email or not phone.isdigit() or len(phone) != 8:
            return None, ""
        return {"email": email, "phone": phone}, "legacy"
    if len(parts) != 5:
        return None, ""
    kind, email, phone, issued_raw, seen_raw = parts
    if kind != "id" or "@" not in email or not phone.isdigit() or len(phone) != 8:
        return None, ""
    try:
        issued_at = int(issued_raw)
        last_activity = int(seen_raw)
    except ValueError:
        return None, ""
    designer = {
        "email": email,
        "phone": phone,
        "issued_at": str(issued_at),
        "last_activity": str(last_activity),
    }
    reason = session_ttl.expiry_reason(issued_at, last_activity)
    if reason:
        return designer, reason
    return designer, ""


def read_id_session(token: str | None) -> dict[str, str] | None:
    designer, reason = inspect_id_session(token)
    if reason or designer is None:
        return None
    return designer


def refresh_id_session(designer: dict[str, str]) -> str:
    return issue_id_session(
        designer["email"],
        designer["phone"],
        issued_at=int(designer.get("issued_at") or session_ttl.now()),
        last_activity=session_ttl.now(),
    )
