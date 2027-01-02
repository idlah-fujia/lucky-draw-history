"""Win redemption status: labels, precedence, Status-tab storage, and cache.

Each win keeps the pipeline id (`pre:…`, `rc:…`, `spin:…`) as `win_id`.
Displayed status is resolved in this order: admin manual row, claim-system
status for spin wins, imported form status, otherwise Unclaimed.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.claim_sheet import ClaimSheetError, claim_backend, claims_configured
from app.claims import (
    STATUS_DELIVERED,
    STATUS_IN_PROGRESS,
    STATUS_REOPENED,
    STATUS_SUBMITTED,
    effective_status,
)
from app.identity import mask_phone
from app.phones import phone_tokens
from app.refresh import clean_str

logger = logging.getLogger(__name__)

SGT = ZoneInfo("Asia/Singapore")
STATUS_TAB = "Status"
STATUS_TTL_SECONDS = 30.0

STATUS_UNCLAIMED = "unclaimed"
STATUS_CLAIMED = "claimed"
STATUS_SUBMITTED_WIN = "submitted"
STATUS_IN_PROGRESS_WIN = "in_progress"
STATUS_VOID = "void"

WIN_STATUSES = (
    STATUS_UNCLAIMED,
    STATUS_CLAIMED,
    STATUS_SUBMITTED_WIN,
    STATUS_IN_PROGRESS_WIN,
    STATUS_VOID,
)

STATUS_LABELS = {
    STATUS_UNCLAIMED: "Click here to claim",
    STATUS_CLAIMED: "Claimed",
    STATUS_SUBMITTED_WIN: "Submitted",
    STATUS_IN_PROGRESS_WIN: "In progress",
    STATUS_VOID: "Void",
}

# Admin dropdown keeps Unclaimed: that control sets a status, it does not start a claim.
STATUS_CHOICE_LABELS = {
    STATUS_UNCLAIMED: "Unclaimed",
    STATUS_CLAIMED: "Claimed",
    STATUS_SUBMITTED_WIN: "Submitted",
    STATUS_IN_PROGRESS_WIN: "In progress",
    STATUS_VOID: "Void",
}

STATUS_COLUMNS = [
    "win_id",
    "status",
    "source",
    "updated_at",
    "updated_by",
    "note",
    "event",
    "firm",
    "homeowner",
    "prize",
    "homeowner_phone_last4",
]

SOURCE_ADMIN = "admin"
SOURCE_IMPORT = "import"

CLAIM_TO_WIN = {
    STATUS_SUBMITTED: STATUS_SUBMITTED_WIN,
    STATUS_IN_PROGRESS: STATUS_IN_PROGRESS_WIN,
    STATUS_DELIVERED: STATUS_CLAIMED,
    STATUS_REOPENED: STATUS_UNCLAIMED,
}

_lock = threading.Lock()
_cache_rows: list[dict[str, str]] | None = None
_cache_at = 0.0
_claim_cache: dict[str, Any] | None = None
_claim_cache_at = 0.0


class StatusError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.status_code = status_code
        super().__init__(message)


def status_label(status: str) -> str:
    return STATUS_LABELS.get(clean_str(status).lower(), STATUS_LABELS[STATUS_UNCLAIMED])


def normalize_status(value: str) -> str:
    text = clean_str(value).lower().replace(" ", "_").replace("-", "_")
    aliases = {
        "unclaimed": STATUS_UNCLAIMED,
        "claimed": STATUS_CLAIMED,
        "submitted": STATUS_SUBMITTED_WIN,
        "in_progress": STATUS_IN_PROGRESS_WIN,
        "inprogress": STATUS_IN_PROGRESS_WIN,
        "void": STATUS_VOID,
    }
    return aliases.get(text, "")


def phone_last4(value: str) -> str:
    tokens = phone_tokens(value)
    if tokens:
        return sorted(tokens)[0][-4:]
    digits = "".join(ch for ch in (value or "") if ch.isdigit())
    if len(digits) >= 10 and digits.startswith("65"):
        digits = digits[-8:]
    return digits[-4:] if len(digits) >= 4 else ""


def now_sgt_iso() -> str:
    return datetime.now(SGT).isoformat(timespec="seconds")


def snapshot_from_row(row: dict[str, str]) -> dict[str, str]:
    return {
        "event": clean_str(row.get("event")),
        "firm": clean_str(row.get("id_firm") or row.get("firm")),
        "homeowner": clean_str(row.get("homeowner") or row.get("homeowner_name")),
        "prize": clean_str(row.get("item_won") or row.get("prize") or row.get("prize_label")),
        "homeowner_phone_last4": phone_last4(row.get("homeowner_number") or row.get("homeowner_phone") or ""),
    }


def _ttl() -> float:
    raw = os.environ.get("STATUS_CACHE_TTL_SECONDS", str(STATUS_TTL_SECONDS))
    try:
        return max(0.0, float(raw))
    except ValueError:
        return STATUS_TTL_SECONDS


def invalidate_status_cache() -> None:
    global _cache_rows, _cache_at, _claim_cache, _claim_cache_at
    with _lock:
        _cache_rows = None
        _cache_at = 0.0
        _claim_cache = None
        _claim_cache_at = 0.0


def reset_status_state() -> None:
    invalidate_status_cache()


def _rows_from_grid(grid: list[list[str]]) -> list[dict[str, str]]:
    if not grid:
        return []
    header = [clean_str(cell).lower() for cell in grid[0]]
    rows: list[dict[str, str]] = []
    for raw in grid[1:]:
        if not any(clean_str(cell) for cell in raw):
            continue
        item = {header[i]: (raw[i] if i < len(raw) else "") for i in range(len(header))}
        win_id = clean_str(item.get("win_id"))
        status = normalize_status(item.get("status", ""))
        if not win_id or not status:
            continue
        rows.append({key: clean_str(item.get(key, "")) for key in STATUS_COLUMNS} | {"win_id": win_id, "status": status})
    return rows


def _grid_from_rows(rows: list[dict[str, str]]) -> list[list[str]]:
    return [STATUS_COLUMNS] + [[row.get(key, "") for key in STATUS_COLUMNS] for row in rows]


def list_status_records(*, force: bool = False) -> list[dict[str, str]]:
    """Read the Status tab once, then reuse the cached grid until TTL or a write."""
    global _cache_rows, _cache_at
    now = time.monotonic()
    with _lock:
        if not force and _cache_rows is not None and (now - _cache_at) < _ttl():
            return [dict(row) for row in _cache_rows]
    if not claims_configured():
        with _lock:
            _cache_rows = []
            _cache_at = now
        return []
    try:
        from app.claim_sheet import cached_status_grid

        grid = cached_status_grid(force=force)
    except Exception as exc:
        logger.warning("status tab read failed (%s)", exc.__class__.__name__)
        with _lock:
            if _cache_rows is not None:
                return [dict(row) for row in _cache_rows]
        return []
    rows = _rows_from_grid(grid)
    with _lock:
        _cache_rows = rows
        _cache_at = time.monotonic()
    return [dict(row) for row in rows]


def status_maps() -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    admin: dict[str, dict[str, str]] = {}
    imported: dict[str, dict[str, str]] = {}
    for row in list_status_records():
        source = clean_str(row.get("source")).lower()
        win_id = row.get("win_id", "")
        if source == SOURCE_ADMIN:
            admin[win_id] = row
        elif source == SOURCE_IMPORT:
            imported[win_id] = row
    return admin, imported


def _claim_indexes() -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    """Map spin entry id -> claim row, and spin entry id -> spin code. One sheet read each."""
    global _claim_cache, _claim_cache_at
    now = time.monotonic()
    with _lock:
        if _claim_cache is not None and (now - _claim_cache_at) < _ttl():
            cached = _claim_cache
            return dict(cached["claims_by_id"]), dict(cached["code_by_id"])
    claims_by_id: dict[str, dict[str, str]] = {}
    code_by_id: dict[str, str] = {}
    if not claims_configured():
        with _lock:
            _claim_cache = {"claims_by_id": claims_by_id, "code_by_id": code_by_id}
            _claim_cache_at = now
        return claims_by_id, code_by_id
    try:
        from app.claim_sheet import list_claims, list_entries

        entries = list_entries()
        claims = list_claims()
    except Exception as exc:
        logger.warning("claim status lookup failed (%s)", exc.__class__.__name__)
        return claims_by_id, code_by_id
    claims_by_code: dict[str, dict[str, str]] = {}
    for claim in claims:
        code = "".join((claim.get("spin_code") or "").split()).upper()
        if code:
            claims_by_code[code] = claim
    for entry in entries:
        entry_id = clean_str(entry.get("id"))
        code = "".join((entry.get("code") or "").split()).upper()
        if not entry_id:
            continue
        if code:
            code_by_id[entry_id] = code
        claim = claims_by_code.get(code) if code else None
        if claim:
            claims_by_id[entry_id] = claim
    with _lock:
        _claim_cache = {"claims_by_id": claims_by_id, "code_by_id": code_by_id}
        _claim_cache_at = time.monotonic()
    return claims_by_id, code_by_id


def claim_status_for_win(win_id: str, claims_by_id: dict[str, dict[str, str]] | None = None) -> str:
    if not (win_id or "").startswith("spin:"):
        return ""
    entry_id = win_id.split(":", 1)[1]
    index = claims_by_id if claims_by_id is not None else _claim_indexes()[0]
    claim = index.get(entry_id)
    if not claim:
        return ""
    current = effective_status(claim, persist=False)
    mapped = CLAIM_TO_WIN.get(clean_str(current.get("status")).lower(), "")
    if mapped == STATUS_UNCLAIMED and clean_str(current.get("status")).lower() == STATUS_REOPENED:
        return ""
    return mapped


def resolve_status(
    win_id: str,
    *,
    admin_map: dict[str, dict[str, str]] | None = None,
    import_map: dict[str, dict[str, str]] | None = None,
    claims_by_id: dict[str, dict[str, str]] | None = None,
) -> str:
    if admin_map is None or import_map is None:
        admin_map, import_map = status_maps()
    admin = admin_map.get(win_id)
    if admin and normalize_status(admin.get("status", "")):
        return normalize_status(admin.get("status", ""))
    claimed = claim_status_for_win(win_id, claims_by_id)
    if claimed:
        return claimed
    imported = import_map.get(win_id)
    if imported and normalize_status(imported.get("status", "")):
        return normalize_status(imported.get("status", ""))
    return STATUS_UNCLAIMED


def attach_status(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    admin_map, import_map = status_maps()
    claims_by_id, _codes = _claim_indexes()
    attached: list[dict[str, str]] = []
    for row in rows:
        item = dict(row)
        win_id = clean_str(item.get("win_id"))
        status = resolve_status(
            win_id,
            admin_map=admin_map,
            import_map=import_map,
            claims_by_id=claims_by_id,
        )
        item["status"] = status
        item["status_label"] = status_label(status)
        attached.append(item)
    return attached


def _write_records(rows: list[dict[str, str]]) -> None:
    if not claims_configured():
        raise StatusError("Status storage is not available yet.", 503)
    try:
        grid = _grid_from_rows(rows)
        claim_backend().write_status(grid)
    except ClaimSheetError as exc:
        raise StatusError("Status could not be saved. Try again shortly.", 503) from exc
    except Exception as exc:
        logger.warning("status tab write failed (%s)", exc.__class__.__name__)
        raise StatusError("Status could not be saved. Try again shortly.", 503) from exc
    from app.claim_sheet import remember_status_grid

    remember_status_grid(grid)
    invalidate_status_cache()


def upsert_status(
    *,
    win_id: str,
    status: str,
    source: str,
    updated_by: str,
    note: str = "",
    snapshot: dict[str, str] | None = None,
    allow_overwrite_admin: bool = False,
) -> tuple[str, str]:
    """Write one Status row. Returns (old_status, new_status)."""
    wanted = normalize_status(status)
    win_id = clean_str(win_id)
    source = clean_str(source).lower()
    if not win_id:
        raise StatusError("That win could not be identified.")
    if wanted not in WIN_STATUSES:
        raise StatusError("Choose Unclaimed, Claimed, Submitted, In progress, or Void.")
    if source not in {SOURCE_ADMIN, SOURCE_IMPORT}:
        raise StatusError("Status source is not valid.")
    records = list_status_records(force=True)
    existing = next((row for row in records if row.get("win_id") == win_id), None)
    old = STATUS_UNCLAIMED
    if existing:
        old = normalize_status(existing.get("status", "")) or STATUS_UNCLAIMED
        if (
            source == SOURCE_IMPORT
            and clean_str(existing.get("source")).lower() == SOURCE_ADMIN
            and not allow_overwrite_admin
        ):
            raise StatusError("An admin status is already set for that win.")
    snap = snapshot or {}
    record = {
        "win_id": win_id,
        "status": wanted,
        "source": source,
        "updated_at": now_sgt_iso(),
        "updated_by": clean_str(updated_by),
        "note": clean_str(note)[:180],
        "event": clean_str(snap.get("event")),
        "firm": clean_str(snap.get("firm")),
        "homeowner": clean_str(snap.get("homeowner")),
        "prize": clean_str(snap.get("prize")),
        "homeowner_phone_last4": phone_last4(snap.get("homeowner_phone_last4") or snap.get("homeowner_number") or ""),
    }
    updated = [row for row in records if row.get("win_id") != win_id]
    updated.append(record)
    updated.sort(key=lambda row: row.get("win_id", ""))
    _write_records(updated)
    return old, wanted


def current_stored(win_id: str) -> dict[str, str] | None:
    wanted = clean_str(win_id)
    for row in list_status_records():
        if row.get("win_id") == wanted:
            return row
    return None


def masked_phone_display(value: str) -> str:
    return mask_phone(value)
