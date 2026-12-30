"""Synchronizer CSRF tokens for HTML POST forms."""

from __future__ import annotations

import hmac
import secrets
from urllib.parse import urlsplit

from starlette.requests import Request

CSRF_COOKIE = "ldh_csrf"
CSRF_FIELD = "csrf_token"
SAFE_FETCH_SITES = {"same-origin", "same-site", "none"}


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_tokens_match(given: str, expected: str) -> bool:
    if not given or not expected:
        return False
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


def request_is_https(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return proto.split(",")[0].strip().lower() == "https"


def _forwarded_host(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-host", "")
    if forwarded.strip():
        return forwarded.split(",")[0].strip()
    host = request.headers.get("host", "").strip()
    if host:
        return host
    return request.url.netloc


def allowed_origins(request: Request) -> set[str]:
    """Origins this app will accept on a state-changing POST.

    Render terminates TLS and forwards the public host in Host or
    X-Forwarded-Host. TestClient uses http://testserver.
    """
    proto = "https" if request_is_https(request) else "http"
    origins: set[str] = set()
    for host in (_forwarded_host(request), request.headers.get("host", "").strip(), request.url.netloc):
        if host:
            origins.add(f"{proto}://{host}".rstrip("/").lower())
    base = str(request.base_url).rstrip("/").lower()
    if base:
        origins.add(base)
    return origins


def origin_allowed(request: Request) -> bool:
    origin = request.headers.get("origin", "").strip()
    # Chrome sends Origin: null on same-origin form POSTs when Referrer-Policy
    # is no-referrer. Treat that as missing and rely on Sec-Fetch-Site + token.
    if not origin or origin.lower() == "null":
        return True
    parsed = urlsplit(origin)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    candidate = f"{parsed.scheme}://{parsed.netloc}".rstrip("/").lower()
    return candidate in allowed_origins(request)


def fetch_site_allowed(request: Request) -> bool:
    site = request.headers.get("sec-fetch-site", "").strip().lower()
    if not site:
        return True
    return site in SAFE_FETCH_SITES
