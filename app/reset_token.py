"""Signed single-use set-password links. Tokens are never stored in plaintext."""

from __future__ import annotations

import time

from app.session import _sign, _unsign

RESET_TTL = 24 * 60 * 60


def issue_reset_token(*, email: str, nonce: str) -> str:
    body = f"setpw:{email}:{nonce}:{int(time.time()) + RESET_TTL}".encode("utf-8")
    return _sign(body)


def reset_token_problem(token: str | None) -> str:
    raw = _unsign(token or "")
    if raw is None:
        return "invalid"
    try:
        kind, email, nonce, expiry = raw.decode("utf-8").split(":", 3)
    except ValueError:
        return "invalid"
    if kind != "setpw" or "@" not in email or not nonce:
        return "invalid"
    try:
        if int(expiry) < int(time.time()):
            return "expired"
    except ValueError:
        return "invalid"
    return ""


def read_reset_token(token: str | None) -> dict[str, str] | None:
    if reset_token_problem(token):
        return None
    raw = _unsign(token or "")
    if raw is None:
        return None
    _kind, email, nonce, _expiry = raw.decode("utf-8").split(":", 3)
    return {"email": email, "nonce": nonce}
