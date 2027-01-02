"""Signed admin session cookie for email-and-password sign-in."""

from __future__ import annotations

from app.session import _sign, _unsign
from app import session_ttl

ADMIN_COOKIE = "ldh_admin"


def issue_admin_session(
    *,
    email: str,
    role: str,
    password_version: str = "0",
    break_glass: bool = False,
    issued_at: int | None = None,
    last_activity: int | None = None,
) -> str:
    if role not in ("owner", "admin"):
        raise ValueError("unknown admin role")
    flag = "1" if break_glass else "0"
    version = str(password_version or "0")
    stamp = session_ttl.now()
    issued = int(issued_at if issued_at is not None else stamp)
    seen = int(last_activity if last_activity is not None else stamp)
    body = f"admin:{email}:{role}:{flag}:{version}:{issued}:{seen}".encode("utf-8")
    return _sign(body)


def inspect_admin_session(token: str | None) -> tuple[dict[str, str] | None, str]:
    raw = _unsign(token or "")
    if raw is None:
        return None, ""
    try:
        parts = raw.decode("utf-8").split(":")
    except UnicodeDecodeError:
        return None, ""
    if len(parts) == 6:
        kind, email, role, flag, version, _expiry = parts
        if kind != "admin" or role not in ("owner", "admin"):
            return None, ""
        return {
            "email": email,
            "role": role,
            "break_glass": "1" if flag == "1" else "0",
            "password_version": version or "0",
        }, "legacy"
    if len(parts) != 7:
        return None, ""
    kind, email, role, flag, version, issued_raw, seen_raw = parts
    if kind != "admin" or role not in ("owner", "admin"):
        return None, ""
    try:
        issued_at = int(issued_raw)
        last_activity = int(seen_raw)
    except ValueError:
        return None, ""
    account = {
        "email": email,
        "role": role,
        "break_glass": "1" if flag == "1" else "0",
        "password_version": version or "0",
        "issued_at": str(issued_at),
        "last_activity": str(last_activity),
    }
    reason = session_ttl.expiry_reason(issued_at, last_activity)
    if reason:
        return account, reason
    return account, ""


def read_admin_session(token: str | None) -> dict[str, str] | None:
    account, reason = inspect_admin_session(token)
    if reason or account is None:
        return None
    return account


def refresh_admin_session(account: dict[str, str]) -> str:
    return issue_admin_session(
        email=account["email"],
        role=account.get("role") or "admin",
        password_version=account.get("password_version") or "0",
        break_glass=account.get("break_glass") == "1",
        issued_at=int(account.get("issued_at") or session_ttl.now()),
        last_activity=session_ttl.now(),
    )
