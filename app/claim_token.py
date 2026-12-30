"""Signed claim links shared with the Sure-Win Spin site.

token = {payload}.{sig}
payload = base64url (no padding) of the spin code with spaces removed and uppercased
sig = base64url (no padding) of HMAC-SHA256(key=CLAIM_LINK_SECRET, msg=payload bytes)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re

_CODE = re.compile(r"^[A-Z0-9]{6,16}$")


def claim_secret() -> str:
    return os.environ.get("CLAIM_LINK_SECRET", "").strip()


def claims_available() -> bool:
    return bool(claim_secret())


def claim_base_url() -> str:
    return (os.environ.get("CLAIM_BASE_URL", "").strip() or "https://history.renofiesta.sg").rstrip("/")


def normalize_spin_code(value: str) -> str:
    return re.sub(r"\s+", "", value or "").upper()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes | None:
    if not value or re.search(r"[^A-Za-z0-9_-]", value):
        return None
    padded = value + "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception:
        return None


def issue_claim_token(spin_code: str, secret: str | None = None) -> str:
    key = (secret if secret is not None else claim_secret()).encode("utf-8")
    if not key:
        raise ValueError("CLAIM_LINK_SECRET is not set")
    code = normalize_spin_code(spin_code)
    if not _CODE.fullmatch(code):
        raise ValueError("spin code is not usable")
    payload = _b64url(code.encode("ascii"))
    digest = hmac.new(key, payload.encode("ascii"), hashlib.sha256).digest()
    return f"{payload}.{_b64url(digest)}"


def verify_claim_token(token: str, secret: str | None = None) -> str | None:
    key_text = secret if secret is not None else claim_secret()
    if not key_text or not token or token.count(".") != 1:
        return None
    payload, given_sig = token.split(".", 1)
    raw = _b64url_decode(payload)
    given = _b64url_decode(given_sig)
    if raw is None or given is None or len(given) != 32:
        return None
    expected = hmac.new(key_text.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).digest()
    if not hmac.compare_digest(given, expected):
        return None
    try:
        code = raw.decode("ascii")
    except UnicodeDecodeError:
        return None
    if normalize_spin_code(code) != code or not _CODE.fullmatch(code):
        return None
    return code


def claim_url(spin_code: str, secret: str | None = None) -> str:
    return f"{claim_base_url()}/claim/{issue_claim_token(spin_code, secret)}"
