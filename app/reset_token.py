"""Signed single-use set-password links. Tokens are never stored in plaintext."""

from __future__ import annotations

import time

from app.session import _sign, _unsign

RESET_TTL = 24 * 60 * 60


def issue_reset_token(*, email: str, nonce: str) -> str:
    body = f"setpw:{email}:{nonce}:{int(time.time()) + RESET_TTL}".encode("utf-8")
    return _sign(body)


def read_reset_token(token: str | None) -> dict[str, str] | None:
    raw = _unsign(token or "")
    if raw is None:
        return None
    try:
        kind, email, nonce, expiry = raw.decode("utf-8").split(":", 3)
    except ValueError:
        return None
    if kind != "setpw" or "@" not in email or not nonce:
        return None
    try:
        if int(expiry) < int(time.time()):
            return None
    except ValueError:
        return None
    return {"email": email, "nonce": nonce}
