"""Read-only Google Sheets helper for the Sure-Win Spin spreadsheet.

The spin site writes with a service account and the full spreadsheets scope.
This module asks only for spreadsheets.readonly and issues GET requests to
the Sheets values API. Token exchange is the only POST, and it goes to
Google's OAuth endpoint. Environment variables are read on each call so
importing the module does not require them.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

logger = logging.getLogger(__name__)

READ_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SHEETS_HOST = "sheets.googleapis.com"

_token: str = ""
_token_exp: float = 0.0


class SheetsError(Exception):
    def __init__(self, message: str, status: int = 0):
        self.status = status
        super().__init__(message)


def sheets_configured() -> bool:
    return bool(_sheet_id() and _account_email() and _private_key_pem())


def _sheet_id() -> str:
    return os.environ.get("GOOGLE_SHEETS_ID", "").strip()


def _account_email() -> str:
    return os.environ.get("GOOGLE_SERVICE_ACCOUNT_EMAIL", "").strip()


def _private_key_pem() -> str:
    key = os.environ.get("GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY", "")
    key = key.strip()
    if (key.startswith('"') and key.endswith('"')) or (key.startswith("'") and key.endswith("'")):
        key = key[1:-1]
    return key.replace("\\n", "\n").strip()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _sign_jwt(email: str, pem: str) -> str:
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    claim = _b64url(
        json.dumps(
            {
                "iss": email,
                "scope": READ_SCOPE,
                "aud": TOKEN_URL,
                "iat": now,
                "exp": now + 3600,
            },
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = f"{header}.{claim}".encode("ascii")
    try:
        key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
        signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    except Exception as exc:
        raise SheetsError("google private key is not usable") from exc
    return f"{header}.{claim}.{_b64url(signature)}"


def _access_token() -> str:
    global _token, _token_exp
    now = time.time()
    if _token and now < _token_exp - 60:
        return _token
    email = _account_email()
    pem = _private_key_pem()
    if not email or not pem:
        raise SheetsError("spin sheet is not configured")
    assertion = _sign_jwt(email, pem)
    body = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        }
    ).encode("ascii")
    request = urllib.request.Request(
        TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        raise SheetsError(f"google token request failed ({exc.code})", exc.code) from exc
    except urllib.error.URLError as exc:
        raise SheetsError("google token connection failed") from exc
    token = str(payload.get("access_token") or "")
    if not token:
        raise SheetsError("google token response was empty")
    _token = token
    try:
        _token_exp = now + float(payload.get("expires_in") or 3600)
    except (TypeError, ValueError):
        _token_exp = now + 3600
    return _token


def reset_token_cache() -> None:
    global _token, _token_exp
    _token = ""
    _token_exp = 0.0


def get_values(range_a1: str) -> list[list[str]]:
    """GET one A1 range. Never writes."""
    sheet_id = _sheet_id()
    if not sheet_id or not sheets_configured():
        raise SheetsError("spin sheet is not configured")
    encoded_id = urllib.parse.quote(sheet_id, safe="")
    encoded_range = urllib.parse.quote(range_a1, safe="")
    url = f"https://{SHEETS_HOST}/v4/spreadsheets/{encoded_id}/values/{encoded_range}"
    request = urllib.request.Request(
        url,
        headers={"Authorization": "Bearer " + _access_token()},
        method="GET",
    )
    if request.get_method() != "GET":
        raise SheetsError("spin sheet helper refused a non-GET request")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        raise SheetsError(f"spin sheet read failed ({exc.code})", exc.code) from exc
    except urllib.error.URLError as exc:
        raise SheetsError("spin sheet connection failed") from exc
    values = payload.get("values") if isinstance(payload, dict) else None
    if values is None:
        return []
    if not isinstance(values, list):
        raise SheetsError("spin sheet response was not a grid")
    grid: list[list[str]] = []
    for row in values:
        if not isinstance(row, list):
            continue
        grid.append(["" if cell is None else str(cell) for cell in row])
    return grid
