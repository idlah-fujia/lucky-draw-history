"""Signed designer session cookie, scoped to one email and phone."""

from __future__ import annotations

import time

from app.session import _sign, _unsign

ID_COOKIE = "ldh_id"
ID_MAX_AGE = 7 * 24 * 60 * 60


def issue_id_session(email: str, phone: str) -> str:
    body = f"id:{email}:{phone}:{int(time.time()) + ID_MAX_AGE}".encode("utf-8")
    return _sign(body)


def read_id_session(token: str | None) -> dict[str, str] | None:
    raw = _unsign(token or "")
    if raw is None:
        return None
    try:
        kind, email, phone, expiry = raw.decode("utf-8").split(":", 3)
    except ValueError:
        return None
    if kind != "id" or "@" not in email or not phone.isdigit() or len(phone) != 8:
        return None
    try:
        if int(expiry) < int(time.time()):
            return None
    except ValueError:
        return None
    return {"email": email, "phone": phone}
