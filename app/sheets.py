"""Google Sheets helper for the Sure-Win Spin spreadsheet.

History reads still use GET. Writes use the full spreadsheets scope
and may touch only the Claims, Admins, Activity, and Status tabs. Entries, Events,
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
import random
import threading
import time
import urllib.parse

import httpx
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
STATUS_TAB = "Status"
WRITABLE_TABS = {CLAIMS_TAB, ADMINS_TAB, ACTIVITY_TAB, STATUS_TAB}

RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 4

_lock = threading.Lock()
_tokens: dict[str, tuple[str, float]] = {}
_http: httpx.Client | None = None
_known_tabs: set[str] = set()
_tabs_loaded = False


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


def _client() -> httpx.Client:
    global _http
    with _lock:
        if _http is None:
            _http = httpx.Client(
                timeout=httpx.Timeout(60.0, connect=15.0),
                limits=httpx.Limits(max_keepalive_connections=8, max_connections=8),
                headers={"Accept": "application/json"},
            )
        return _http


def _sleep_backoff(attempt: int) -> None:
    delay = min(8.0, 0.4 * (2 ** (attempt - 1)))
    time.sleep(delay + random.uniform(0, delay * 0.25))


def _send(method: str, url: str, *, headers: dict[str, str], content: bytes | None = None, timeout: float = 60.0) -> httpx.Response:
    last_status = 0
    last_error: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = _client().request(method, url, headers=headers, content=content, timeout=timeout)
        except httpx.RequestError as exc:
            last_error = exc
            logger.warning("sheets connection failed attempt=%s", attempt)
            if attempt >= MAX_ATTEMPTS:
                raise SheetsError("spin sheet connection failed") from exc
            _sleep_backoff(attempt)
            continue
        last_status = response.status_code
        if response.status_code in RETRY_STATUSES and attempt < MAX_ATTEMPTS:
            logger.warning("sheets request failed status=%s attempt=%s", response.status_code, attempt)
            _sleep_backoff(attempt)
            continue
        if response.status_code >= 400:
            logger.warning("sheets request failed status=%s", response.status_code)
            raise SheetsError(f"spin sheet request failed ({response.status_code})", response.status_code)
        return response
    if last_error is not None:
        raise SheetsError("spin sheet connection failed") from last_error
    raise SheetsError(f"spin sheet request failed ({last_status})", last_status)


def _access_token(scope: str = READ_SCOPE) -> str:
    now = time.time()
    with _lock:
        cached = _tokens.get(scope)
        if cached and now < cached[1] - 60:
            return cached[0]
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
    try:
        response = _send(
            "POST",
            TOKEN_URL,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            content=body,
            timeout=30.0,
        )
        payload = response.json()
    except SheetsError as exc:
        raise SheetsError(f"google token request failed ({exc.status})", exc.status) from exc
    except json.JSONDecodeError as exc:
        raise SheetsError("google token response was empty") from exc
    token = str(payload.get("access_token") or "")
    if not token:
        raise SheetsError("google token response was empty")
    try:
        expires = now + float(payload.get("expires_in") or 3600)
    except (TypeError, ValueError):
        expires = now + 3600
    with _lock:
        _tokens[scope] = (token, expires)
    return token


def reset_token_cache() -> None:
    global _http, _tabs_loaded
    with _lock:
        _tokens.clear()
        _known_tabs.clear()
        _tabs_loaded = False
        client = _http
        _http = None
    if client is not None:
        try:
            client.close()
        except Exception:
            pass


def _grid_from_payload(payload: object) -> list[list[str]]:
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


def get_values(range_a1: str) -> list[list[str]]:
    """GET one A1 range. Never writes."""
    sheet_id = _sheet_id()
    if not sheet_id or not sheets_configured():
        raise SheetsError("spin sheet is not configured")
    encoded_id = urllib.parse.quote(sheet_id, safe="")
    encoded_range = urllib.parse.quote(range_a1, safe="")
    url = f"https://{SHEETS_HOST}/v4/spreadsheets/{encoded_id}/values/{encoded_range}"
    response = _send(
        "GET",
        url,
        headers={"Authorization": "Bearer " + _access_token(READ_SCOPE)},
        timeout=60.0,
    )
    try:
        payload = response.json()
    except json.JSONDecodeError as exc:
        raise SheetsError("spin sheet response was not a grid") from exc
    return _grid_from_payload(payload)


def _writable_tab(range_a1: str) -> str:
    text = (range_a1 or "").strip()
    tab = text.split("!", 1)[0]
    return tab if tab in WRITABLE_TABS else ""


def _claims_range_ok(range_a1: str) -> bool:
    return _writable_tab(range_a1) == CLAIMS_TAB


def _write_token() -> str:
    return _access_token(WRITE_SCOPE)


def _load_tab_titles() -> set[str]:
    sheet_id = _sheet_id()
    if not sheet_id or not sheets_configured():
        raise SheetsError("spin sheet is not configured")
    encoded_id = urllib.parse.quote(sheet_id, safe="")
    meta_url = f"https://{SHEETS_HOST}/v4/spreadsheets/{encoded_id}?fields=sheets.properties.title"
    response = _send(
        "GET",
        meta_url,
        headers={"Authorization": "Bearer " + _write_token()},
        timeout=30.0,
    )
    try:
        payload = response.json()
    except json.JSONDecodeError as exc:
        raise SheetsError("spin sheet metadata read failed") from exc
    titles: set[str] = set()
    for sheet in payload.get("sheets") or []:
        title = ((sheet or {}).get("properties") or {}).get("title")
        if title:
            titles.add(str(title))
    return titles


def _create_tab(tab: str) -> None:
    sheet_id = _sheet_id()
    encoded_id = urllib.parse.quote(sheet_id, safe="")
    body = json.dumps({"requests": [{"addSheet": {"properties": {"title": tab}}}]}).encode("utf-8")
    _send(
        "POST",
        f"https://{SHEETS_HOST}/v4/spreadsheets/{encoded_id}:batchUpdate",
        headers={
            "Authorization": "Bearer " + _write_token(),
            "Content-Type": "application/json",
        },
        content=body,
        timeout=30.0,
    )


def ensure_writable_tabs() -> None:
    """Check Claims, Admins, Activity, and Status once and create any that are missing."""
    global _tabs_loaded
    if not sheets_configured():
        return
    with _lock:
        if _tabs_loaded and WRITABLE_TABS <= _known_tabs:
            return
    titles = _load_tab_titles()
    for tab in WRITABLE_TABS:
        if tab not in titles:
            _create_tab(tab)
            titles.add(tab)
    with _lock:
        _known_tabs.update(titles)
        _tabs_loaded = True


def ensure_tab(tab: str) -> None:
    """Create Claims, Admins, Activity, or Status when missing. Other tabs are not changed."""
    if tab not in WRITABLE_TABS:
        raise SheetsError("sheet helper refused to create a non-writable tab")
    if not sheets_configured():
        raise SheetsError("spin sheet is not configured")
    with _lock:
        if tab in _known_tabs:
            return
        loaded = _tabs_loaded
    if not loaded:
        ensure_writable_tabs()
        with _lock:
            if tab in _known_tabs:
                return
    titles = _load_tab_titles()
    if tab not in titles:
        _create_tab(tab)
        titles.add(tab)
    with _lock:
        _known_tabs.update(titles)


def ensure_claims_tab() -> None:
    ensure_tab(CLAIMS_TAB)


def mark_tab_missing(tab: str) -> None:
    with _lock:
        _known_tabs.discard(tab)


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
    _send(
        "PUT",
        url,
        headers={
            "Authorization": "Bearer " + _write_token(),
            "Content-Type": "application/json",
        },
        content=body,
        timeout=60.0,
    )


def put_claims_values(grid: list[list[str]]) -> None:
    """Replace the Claims tab values. Writes to any other tab are refused."""
    put_tab_values(CLAIMS_TAB, grid)


def append_tab_values(tab: str, rows: list[list[str]]) -> None:
    """Append rows to a writable tab. Entries and every other spin tab stay read-only."""
    if tab not in WRITABLE_TABS:
        raise SheetsError("sheet writer refused a non-writable tab")
    if not rows:
        return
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
    _send(
        "POST",
        url,
        headers={
            "Authorization": "Bearer " + _write_token(),
            "Content-Type": "application/json",
        },
        content=body,
        timeout=60.0,
    )
