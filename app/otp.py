"""Hashed one-time codes for designer and admin email sign-in."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from typing import Any

from app.session import _sign, _unsign

OTP_COOKIE = "ldh_otp"
OTP_TTL = 10 * 60
OTP_MAX_TRIES = 5
CODE_SENT = "If those details match our records, a code is on its way."


def _hash_code(code: str, nonce: str) -> str:
    material = f"{nonce}:{code}".encode("utf-8")
    return hmac.new(os.environ.get("SESSION_SECRET", "otp").encode("utf-8"), material, hashlib.sha256).hexdigest()


def issue_otp(*, purpose: str, email: str, phone: str = "", send: bool) -> tuple[str, str]:
    """Return (cookie value, plaintext code). The code is empty when send is false."""
    code = f"{secrets.randbelow(1_000_000):06d}" if send else ""
    nonce = secrets.token_hex(8)
    payload = {
        "purpose": purpose,
        "email": email,
        "phone": phone,
        "nonce": nonce,
        "hash": _hash_code(code, nonce) if send else "",
        "exp": int(time.time()) + OTP_TTL,
        "tries": 0,
        "sent": bool(send),
    }
    import base64
    import json

    packed = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).rstrip(b"=").decode("ascii")
    return _sign(packed.encode("ascii")), code


def read_otp(token: str | None) -> dict[str, Any] | None:
    raw = _unsign(token or "")
    if raw is None:
        return None
    import base64
    import json

    try:
        padded = raw.decode("ascii") + "=" * (-len(raw.decode("ascii")) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    try:
        if int(payload.get("exp") or 0) < int(time.time()):
            return None
    except (TypeError, ValueError):
        return None
    return payload


def check_otp(token: str | None, code: str, *, purpose: str) -> tuple[dict[str, Any] | None, str | None, str]:
    """Return (payload, error, updated cookie). Cookie is rewritten after a failed try."""
    payload = read_otp(token)
    if payload is None or payload.get("purpose") != purpose:
        return None, "That code is not valid. Request a new one.", ""
    tries = int(payload.get("tries") or 0)
    if tries >= OTP_MAX_TRIES:
        return None, "Too many attempts. Request a new code.", ""
    given = "".join(ch for ch in (code or "") if ch.isdigit())
    expected = str(payload.get("hash") or "")
    nonce = str(payload.get("nonce") or "")
    ok = bool(payload.get("sent")) and len(given) == 6 and hmac.compare_digest(_hash_code(given, nonce), expected)
    if ok:
        return payload, None, ""
    payload["tries"] = tries + 1
    import base64
    import json

    packed = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).rstrip(b"=").decode("ascii")
    updated = _sign(packed.encode("ascii"))
    if payload["tries"] >= OTP_MAX_TRIES:
        return None, "Too many attempts. Request a new code.", updated
    return None, "That code is not valid. Try again.", updated
