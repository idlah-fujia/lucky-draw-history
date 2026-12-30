"""HMAC-signed cookies for the admin session and the staff phone lookup."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import secrets
import time

logger = logging.getLogger(__name__)

SESSION_COOKIE = "ldh_session"
PHONE_COOKIE = "ldh_phone"
MAX_AGE = 12 * 60 * 60
PHONE_MAX_AGE = 5 * 60

_ephemeral = ""


def signing_secret() -> str:
    global _ephemeral
    configured = os.environ.get("SESSION_SECRET", "").strip()
    if configured:
        return configured
    if not _ephemeral:
        _ephemeral = secrets.token_hex(32)
        logger.warning("SESSION_SECRET is not set; using an ephemeral signing key")
    return _ephemeral


def passwords_match(given: str, expected: str) -> bool:
    if not expected:
        return False
    return hmac.compare_digest(
        hashlib.sha256(given.encode("utf-8")).digest(),
        hashlib.sha256(expected.encode("utf-8")).digest(),
    )


def _sign(body: bytes) -> str:
    payload = base64.urlsafe_b64encode(body).decode("ascii").rstrip("=")
    digest = hmac.new(signing_secret().encode("utf-8"), payload.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload}.{digest}"


def _unsign(token: str) -> bytes | None:
    if not token or "." not in token:
        return None
    payload, digest = token.rsplit(".", 1)
    expected = hmac.new(signing_secret().encode("utf-8"), payload.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(digest, expected):
        return None
    padded = payload + "=" * (-len(payload) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception:
        return None


def _password_fingerprint(role: str = "admin") -> str:
    """Binds a session to the current password, so changing the password signs everyone out."""
    if role == "viewer":
        material = "ldh-session-viewer:" + configured_viewer_password()
    else:
        material = "ldh-session:" + configured_password()
    return hmac.new(signing_secret().encode("utf-8"), material.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def configured_password() -> str:
    """ADMIN_PASSWORD, or APP_PASSWORD if ADMIN_PASSWORD is not set. Empty means sign-in is impossible."""
    primary = os.environ.get("ADMIN_PASSWORD", "").strip()
    if primary:
        return primary
    return os.environ.get("APP_PASSWORD", "").strip()


def configured_viewer_password() -> str:
    """Optional VIEWER_PASSWORD. Empty means viewer sign-in is disabled."""
    return os.environ.get("VIEWER_PASSWORD", "").strip()


def issue_session_token(role: str) -> str:
    if role not in ("admin", "viewer"):
        raise ValueError("unknown session role")
    body = f"{role}:{int(time.time()) + MAX_AGE}:{_password_fingerprint(role)}".encode("ascii")
    return _sign(body)


def issue_admin_token() -> str:
    return issue_session_token("admin")


def session_role(token: str | None) -> str | None:
    if not configured_password():
        return None
    raw = _unsign(token or "")
    if raw is None:
        return None
    try:
        role, expiry, fingerprint = raw.decode("ascii").split(":", 2)
    except ValueError:
        return None
    if role == "admin":
        expected = _password_fingerprint("admin")
    elif role == "viewer":
        if not configured_viewer_password():
            return None
        expected = _password_fingerprint("viewer")
    else:
        return None
    if not hmac.compare_digest(fingerprint, expected):
        return None
    try:
        if int(expiry) < int(time.time()):
            return None
    except ValueError:
        return None
    return role


def admin_token_ok(token: str | None) -> bool:
    return session_role(token) == "admin"


def issue_phone_token(number: str) -> str:
    body = f"phone:{number}:{int(time.time()) + PHONE_MAX_AGE}".encode("ascii")
    return _sign(body)


def read_phone_token(token: str | None) -> str | None:
    raw = _unsign(token or "")
    if raw is None:
        return None
    try:
        kind, number, expiry = raw.decode("ascii").split(":", 2)
    except ValueError:
        return None
    if kind != "phone" or not number.isdigit() or len(number) != 8:
        return None
    try:
        if int(expiry) < int(time.time()):
            return None
    except ValueError:
        return None
    return number
