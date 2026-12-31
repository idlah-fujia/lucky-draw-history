"""Signed admin session cookie for email sign-in and break-glass owner login."""

from __future__ import annotations

import time

from app.session import _sign, _unsign

ADMIN_COOKIE = "ldh_admin"
ADMIN_MAX_AGE = 12 * 60 * 60


def issue_admin_session(*, email: str, role: str, password_version: str = "0", break_glass: bool = False) -> str:
    if role not in ("owner", "admin"):
        raise ValueError("unknown admin role")
    flag = "1" if break_glass else "0"
    version = str(password_version or "0")
    body = f"admin:{email}:{role}:{flag}:{version}:{int(time.time()) + ADMIN_MAX_AGE}".encode("utf-8")
    return _sign(body)


def read_admin_session(token: str | None) -> dict[str, str] | None:
    raw = _unsign(token or "")
    if raw is None:
        return None
    try:
        kind, email, role, flag, version, expiry = raw.decode("utf-8").split(":", 5)
    except ValueError:
        return None
    if kind != "admin" or role not in ("owner", "admin"):
        return None
    try:
        if int(expiry) < int(time.time()):
            return None
    except ValueError:
        return None
    return {
        "email": email,
        "role": role,
        "break_glass": "1" if flag == "1" else "0",
        "password_version": version or "0",
    }
