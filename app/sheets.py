"""Google Sheets helper for the Sure-Win Spin spreadsheet.

History reads still use GET. Writes use the full spreadsheets scope
and may touch only the Claims, Admins, and Activity tabs. Entries, Events,
and every other tab stay read-only in this module. Token exchange is the
only auth POST.
Environment variables are read on each call so importing the module does
not require them.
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
WRITE_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SHEETS_HOST = "sheets.googleapis.com"
CLAIMS_TAB = "Claims"
ADMINS_TAB = "Admins"
ACTIVITY_TAB = "Activity"
WRITABLE_TABS = {CLAIMS_TAB, ADMINS_TAB, ACTIVITY_TAB}

_token: str = ""
_token_exp: float = 0.0
_token_scope: str = ""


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


def _sign_jwt(email: str, pem: str, scope: str = READ_SCOPE) -> str:
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    claim = _b64url(
        json.dumps(
            {
                "iss": email,
                "scope": scope,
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


def _access_token(scope: str = READ_SCOPE) -> str:
    global _token, _token_exp, _token_scope
    now = time.time()
    if _token and _token_scope == scope and now < _token_exp - 60:
        return _token
    email = _account_email()
    pem = _private_key_pem()
    if not email or not pem:
        raise SheetsError("spin sheet is not configured")
    assertion = _sign_jwt(email, pem, scope)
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
    _token_scope = scope
    try:
        _token_exp = now + float(payload.get("expires_in") or 3600)
    except (TypeError, ValueError):
        _token_exp = now + 3600
    return _token


def reset_token_cache() -> None:
    global _token, _token_exp, _token_scope
    _token = ""
    _token_exp = 0.0
    _token_scope = ""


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
        headers={"Authorization": "Bearer " + _access_token(READ_SCOPE)},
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


def _writable_tab(range_a1: str) -> str:
    text = (range_a1 or "").strip()
    tab = text.split("!", 1)[0]
    return tab if tab in WRITABLE_TABS else ""


def _claims_range_ok(range_a1: str) -> bool:
    return _writable_tab(range_a1) == CLAIMS_TAB


def _write_token() -> str:
    return _access_token(WRITE_SCOPE)


def ensure_tab(tab: str) -> None:
    """Create Claims, Admins, or Activity when missing. Other tabs are not changed."""
    if tab not in WRITABLE_TABS:
        raise SheetsError("sheet helper refused to create a non-writable tab")
    sheet_id = _sheet_id()
    if not sheet_id or not sheets_configured():
        raise SheetsError("spin sheet is not configured")
    encoded_id = urllib.parse.quote(sheet_id, safe="")
    meta_url = f"https://{SHEETS_HOST}/v4/spreadsheets/{encoded_id}?fields=sheets.properties.title"
    request = urllib.request.Request(
        meta_url,
        headers={"Authorization": "Bearer " + _write_token()},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        raise SheetsError(f"spin sheet metadata read failed ({exc.code})", exc.code) from exc
    except urllib.error.URLError as exc:
        raise SheetsError("spin sheet connection failed") from exc
    titles = []
    for sheet in payload.get("sheets") or []:
        title = ((sheet or {}).get("properties") or {}).get("title")
        if title:
            titles.append(str(title))
    if tab in titles:
        return
    body = json.dumps({"requests": [{"addSheet": {"properties": {"title": tab}}}]}).encode("utf-8")
    create = urllib.request.Request(
        f"https://{SHEETS_HOST}/v4/spreadsheets/{encoded_id}:batchUpdate",
        data=body,
        headers={
            "Authorization": "Bearer " + _write_token(),
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(create, timeout=30) as response:
            response.read()
    except urllib.error.HTTPError as exc:
        raise SheetsError(f"{tab} tab create failed ({exc.code})", exc.code) from exc
    except urllib.error.URLError as exc:
        raise SheetsError("spin sheet connection failed") from exc


def ensure_claims_tab() -> None:
    ensure_tab(CLAIMS_TAB)


def put_tab_values(tab: str, grid: list[list[str]]) -> None:
    """Replace one writable tab. Entries and every other spin tab stay read-only."""
    if tab not in WRITABLE_TABS:
        raise SheetsError("sheet writer refused a non-writable tab")
    range_a1 = f"{tab}!A1"
    sheet_id = _sheet_id()
    if not sheet_id or not sheets_configured():
        raise SheetsError("spin sheet is not configured")
    encoded_id = urllib.parse.quote(sheet_id, safe="")
    encoded_range = urllib.parse.quote(range_a1, safe="")
    url = (
        f"https://{SHEETS_HOST}/v4/spreadsheets/{encoded_id}/values/{encoded_range}"
        "?valueInputOption=RAW"
    )
    body = json.dumps({"range": range_a1, "majorDimension": "ROWS", "values": grid}).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": "Bearer " + _write_token(),
            "Content-Type": "application/json",
        },
        method="PUT",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            response.read()
    except urllib.error.HTTPError as exc:
        raise SheetsError(f"{tab} sheet write failed ({exc.code})", exc.code) from exc
    except urllib.error.URLError as exc:
        raise SheetsError("spin sheet connection failed") from exc


def put_claims_values(grid: list[list[str]]) -> None:
    """Replace the Claims tab values. Writes to any other tab are refused."""
    put_tab_values(CLAIMS_TAB, grid)


def append_tab_values(tab: str, rows: list[list[str]]) -> None:
    """Append rows to a writable tab. Entries and every other spin tab stay read-only."""
    if tab not in WRITABLE_TABS:
        raise SheetsError("sheet writer refused a non-writable tab")
    range_a1 = f"{tab}!A1"
    sheet_id = _sheet_id()
    if not sheet_id or not sheets_configured():
        raise SheetsError("spin sheet is not configured")
    encoded_id = urllib.parse.quote(sheet_id, safe="")
    encoded_range = urllib.parse.quote(range_a1, safe="")
    url = (
        f"https://{SHEETS_HOST}/v4/spreadsheets/{encoded_id}/values/{encoded_range}:append"
        "?valueInputOption=RAW&insertDataOption=INSERT_ROWS"
    )
    body = json.dumps({"range": range_a1, "majorDimension": "ROWS", "values": rows}).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": "Bearer " + _write_token(),
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            response.read()
    except urllib.error.HTTPError as exc:
        raise SheetsError(f"{tab} sheet append failed ({exc.code})", exc.code) from exc
    except urllib.error.URLError as exc:
        raise SheetsError("spin sheet connection failed") from exc
