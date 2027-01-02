"""Claims tab access. Entries and Events stay read-only; only Claims is written."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from app import sheets
from app.spin import ENTRIES_RANGE, EVENTS_RANGE, _header_map, entry_from_row, parse_events_grid

logger = logging.getLogger(__name__)

CLAIMS_TAB = "Claims"
CLAIMS_RANGE = "Claims!A1:AZ"
CLAIM_COLUMNS = [
    "claim_id",
    "spin_code",
    "event",
    "designer_name",
    "designer_phone",
    "id_company",
    "homeowner_name",
    "prize_label",
    "delivery_address",
    "proof_keys",
    "declaration_ack_at",
    "tnc_ack_at",
    "tnc_version",
    "status",
    "submitted_at",
    "in_progress_at",
    "in_progress_by",
    "delivered_at",
    "delivered_by",
    "updated_at",
]

_backend: "ClaimBackend | None" = None
CLAIM_CACHE_TTL_SECONDS = 180
_grid_lock = threading.Lock()
_grid_cache: dict[str, tuple[float, list[list[str]]]] = {}


class ClaimSheetError(Exception):
    pass


class ClaimBackend:
    def entries_grid(self) -> list[list[str]]:
        raise NotImplementedError

    def events_grid(self) -> list[list[str]]:
        raise NotImplementedError

    def claims_grid(self) -> list[list[str]]:
        raise NotImplementedError

    def write_claims(self, grid: list[list[str]]) -> None:
        raise NotImplementedError

    def admins_grid(self) -> list[list[str]]:
        return []

    def write_admins(self, grid: list[list[str]]) -> None:
        raise ClaimSheetError("admin store is read-only")

    def activity_grid(self) -> list[list[str]]:
        return []

    def append_activity(self, row: list[str]) -> None:
        raise ClaimSheetError("activity store is read-only")

    def append_activity_rows(self, rows: list[list[str]]) -> None:
        for row in rows:
            self.append_activity(row)

    def status_grid(self) -> list[list[str]]:
        return []

    def write_status(self, grid: list[list[str]]) -> None:
        raise ClaimSheetError("status store is read-only")


class MemoryClaimBackend(ClaimBackend):
    def __init__(
        self,
        entries: list[list[str]] | None = None,
        events: list[list[str]] | None = None,
        claims: list[list[str]] | None = None,
    ) -> None:
        self.entries = entries or []
        self.events = events or []
        self.claims = claims or []
        self.admins: list[list[str]] = []
        self.activity: list[list[str]] = []
        self.status: list[list[str]] = []

    def entries_grid(self) -> list[list[str]]:
        return [list(row) for row in self.entries]

    def events_grid(self) -> list[list[str]]:
        return [list(row) for row in self.events]

    def claims_grid(self) -> list[list[str]]:
        return [list(row) for row in self.claims]

    def write_claims(self, grid: list[list[str]]) -> None:
        self.claims = [list(row) for row in grid]

    def admins_grid(self) -> list[list[str]]:
        return [list(row) for row in self.admins]

    def write_admins(self, grid: list[list[str]]) -> None:
        self.admins = [list(row) for row in grid]

    def activity_grid(self) -> list[list[str]]:
        return [list(row) for row in self.activity]

    def append_activity(self, row: list[str]) -> None:
        self.append_activity_rows([row])

    def append_activity_rows(self, rows: list[list[str]]) -> None:
        from app.activity import ACTIVITY_COLUMNS

        if not rows:
            return
        if not self.activity:
            self.activity = [list(ACTIVITY_COLUMNS)]
        elif [str(cell).strip().lower() for cell in self.activity[0]] != ACTIVITY_COLUMNS:
            self.activity[0] = list(ACTIVITY_COLUMNS)
        for row in rows:
            self.activity.append(list(row))

    def status_grid(self) -> list[list[str]]:
        return [list(row) for row in self.status]

    def write_status(self, grid: list[list[str]]) -> None:
        self.status = [list(row) for row in grid]


class FileClaimBackend(MemoryClaimBackend):
    """Local JSON fixture for screenshots and development. Not used in production."""

    def __init__(self, path: Path) -> None:
        self.path = path
        payload = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        super().__init__(payload.get("entries") or [], payload.get("events") or [], payload.get("claims") or [])
        self.admins = payload.get("admins") or []
        self.activity = payload.get("activity") or []
        self.status = payload.get("status") or []

    def _persist(self) -> None:
        payload = {
            "entries": self.entries,
            "events": self.events,
            "claims": self.claims,
            "admins": self.admins,
            "activity": self.activity,
            "status": self.status,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(payload), encoding="utf-8")

    def write_claims(self, grid: list[list[str]]) -> None:
        super().write_claims(grid)
        self._persist()

    def write_admins(self, grid: list[list[str]]) -> None:
        super().write_admins(grid)
        self._persist()

    def append_activity(self, row: list[str]) -> None:
        super().append_activity(row)
        self._persist()

    def append_activity_rows(self, rows: list[list[str]]) -> None:
        super().append_activity_rows(rows)
        self._persist()

    def write_status(self, grid: list[list[str]]) -> None:
        super().write_status(grid)
        self._persist()


class GoogleClaimBackend(ClaimBackend):
    def entries_grid(self) -> list[list[str]]:
        return sheets.get_values(ENTRIES_RANGE)

    def events_grid(self) -> list[list[str]]:
        return sheets.get_values(EVENTS_RANGE)

    def _read_writable(self, tab: str, range_a1: str) -> list[list[str]]:
        try:
            return sheets.get_values(range_a1)
        except sheets.SheetsError as exc:
            if exc.status == 400:
                sheets.mark_tab_missing(tab)
                sheets.ensure_tab(tab)
                return sheets.get_values(range_a1)
            raise

    def claims_grid(self) -> list[list[str]]:
        return self._read_writable(CLAIMS_TAB, CLAIMS_RANGE)

    def write_claims(self, grid: list[list[str]]) -> None:
        sheets.ensure_tab(CLAIMS_TAB)
        sheets.put_claims_values(grid)

    def admins_grid(self) -> list[list[str]]:
        return self._read_writable("Admins", "Admins!A1:Z")

    def write_admins(self, grid: list[list[str]]) -> None:
        sheets.ensure_tab("Admins")
        sheets.put_tab_values("Admins", grid)

    def activity_grid(self) -> list[list[str]]:
        grid = self._read_writable("Activity", "Activity!A1:Z")
        from app.activity import ACTIVITY_COLUMNS

        if not grid:
            sheets.ensure_tab("Activity")
            sheets.put_tab_values("Activity", [ACTIVITY_COLUMNS])
            return [ACTIVITY_COLUMNS]
        header = [str(cell).strip().lower() for cell in grid[0]]
        if header != ACTIVITY_COLUMNS:
            sheets.put_tab_values("Activity", [ACTIVITY_COLUMNS] + grid[1:])
            return [ACTIVITY_COLUMNS] + grid[1:]
        return grid

    def append_activity(self, row: list[str]) -> None:
        self.append_activity_rows([row])

    def append_activity_rows(self, rows: list[list[str]]) -> None:
        from app.activity import ACTIVITY_COLUMNS

        if not rows:
            return
        sheets.ensure_tab("Activity")
        grid = self._read_writable("Activity", "Activity!A1:A1")
        if not grid:
            sheets.put_tab_values("Activity", [ACTIVITY_COLUMNS] + [list(row) for row in rows])
            return
        sheets.append_tab_values("Activity", [list(row) for row in rows])

    def status_grid(self) -> list[list[str]]:
        grid = self._read_writable("Status", "Status!A1:Z")
        from app.win_status import STATUS_COLUMNS

        if not grid:
            sheets.ensure_tab("Status")
            sheets.put_tab_values("Status", [STATUS_COLUMNS])
            return [STATUS_COLUMNS]
        header = [str(cell).strip().lower() for cell in grid[0]]
        if header != STATUS_COLUMNS:
            sheets.put_tab_values("Status", [STATUS_COLUMNS] + grid[1:])
            return [STATUS_COLUMNS] + grid[1:]
        return grid

    def write_status(self, grid: list[list[str]]) -> None:
        sheets.ensure_tab("Status")
        sheets.put_tab_values("Status", grid)


def reset_claim_cache() -> None:
    with _grid_lock:
        _grid_cache.clear()


def invalidate_claim_cache(*kinds: str) -> None:
    with _grid_lock:
        if not kinds:
            _grid_cache.clear()
            return
        for kind in kinds:
            _grid_cache.pop(kind, None)


def _cached_grid(kind: str, loader) -> list[list[str]]:
    now = time.time()
    with _grid_lock:
        hit = _grid_cache.get(kind)
        if hit and now - hit[0] < CLAIM_CACHE_TTL_SECONDS:
            return [list(row) for row in hit[1]]
    grid = loader()
    copied = [list(row) for row in grid]
    with _grid_lock:
        _grid_cache[kind] = (time.time(), copied)
    return [list(row) for row in copied]


def cached_status_grid(*, force: bool = False) -> list[list[str]]:
    if force:
        invalidate_claim_cache("status")
    return _cached_grid("status", claim_backend().status_grid)


def remember_status_grid(grid: list[list[str]]) -> None:
    with _grid_lock:
        _grid_cache["status"] = (time.time(), [list(row) for row in grid])


def reset_claim_backend() -> None:
    global _backend
    _backend = None
    reset_claim_cache()
    from app.admin_store import reset_admin_cache

    reset_admin_cache()


def set_claim_backend(backend: ClaimBackend | None) -> None:
    global _backend
    _backend = backend
    reset_claim_cache()
    from app.admin_store import reset_admin_cache

    reset_admin_cache()


def claim_backend() -> ClaimBackend:
    global _backend
    if _backend is not None:
        return _backend
    fixture = os.environ.get("CLAIM_DEV_FIXTURE", "").strip()
    if fixture:
        logger.warning("claim sheet is using a local development fixture")
        _backend = FileClaimBackend(Path(fixture))
        return _backend
    if not sheets.sheets_configured():
        raise ClaimSheetError("claim sheet is not configured")
    _backend = GoogleClaimBackend()
    return _backend


def _cell(row: list[str], columns: dict[str, int], name: str) -> str:
    index = columns.get(name)
    if index is None or index >= len(row):
        return ""
    return str(row[index] or "").strip()


def list_entries() -> list[dict[str, str]]:
    backend = claim_backend()
    grid = _cached_grid("entries", backend.entries_grid)
    if not grid:
        return []
    columns = _header_map(grid[0])
    rows: list[dict[str, str]] = []
    for row in grid[1:]:
        if not any(str(cell).strip() for cell in row):
            continue
        mapped = entry_from_row(row, columns)
        mapped["code"] = "".join(_cell(row, columns, "code").split()).upper()
        mapped["designer_email"] = _cell(row, columns, "designer_email")
        mapped["homeowner_email"] = _cell(row, columns, "homeowner_email")
        rows.append(mapped)
    return rows


def find_designer(email: str, phone: str) -> dict[str, str] | None:
    from app.identity import normalize_designer_phone, normalize_email

    wanted_email = normalize_email(email)
    wanted_phone = normalize_designer_phone(phone)
    if not wanted_email or not wanted_phone:
        return None
    match = None
    for entry in list_entries():
        if normalize_email(entry.get("designer_email", "")) != wanted_email:
            continue
        if normalize_designer_phone(entry.get("designer_phone", "")) != wanted_phone:
            continue
        match = entry
    return match


def find_entry_by_id(entry_id: str) -> dict[str, str] | None:
    wanted = (entry_id or "").strip()
    if not wanted:
        return None
    match: dict[str, str] | None = None
    for entry in list_entries():
        if (entry.get("id") or "").strip() == wanted:
            match = entry
    return match


def find_entry_by_code(code: str) -> dict[str, str] | None:
    backend = claim_backend()
    grid = _cached_grid("entries", backend.entries_grid)
    if not grid:
        return None
    columns = _header_map(grid[0])
    if "code" not in columns:
        logger.warning("spin Entries header is missing the code column")
        return None
    wanted = "".join((code or "").split()).upper()
    match: dict[str, str] | None = None
    for row in grid[1:]:
        raw = _cell(row, columns, "code")
        compact = "".join(raw.split()).upper()
        if compact != wanted:
            continue
        mapped = entry_from_row(row, columns)
        mapped["code"] = compact
        mapped["designer_email"] = _cell(row, columns, "designer_email")
        mapped["homeowner_email"] = _cell(row, columns, "homeowner_email")
        match = mapped
    return match


def event_meta_for(entry: dict[str, str]) -> dict[str, str]:
    backend = claim_backend()
    events = parse_events_grid(_cached_grid("events", backend.events_grid))
    return events.get(entry.get("event_slug", ""), {})


def _claim_from_row(row: list[str], columns: dict[str, int]) -> dict[str, str]:
    return {key: _cell(row, columns, key) for key in CLAIM_COLUMNS}


def list_claims() -> list[dict[str, str]]:
    backend = claim_backend()
    grid = _cached_grid("claims", backend.claims_grid)
    if not grid:
        return []
    columns = _header_map(grid[0])
    rows: list[dict[str, str]] = []
    for row in grid[1:]:
        if not any(str(cell).strip() for cell in row):
            continue
        item = _claim_from_row(row, columns)
        if item.get("claim_id") or item.get("spin_code"):
            rows.append(item)
    return rows


def _claim_key(value: str) -> str:
    from app.claim_token import normalize_claim_key

    return normalize_claim_key(value)


def claims_by_code() -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for item in list_claims():
        key = _claim_key(item.get("spin_code", ""))
        if key:
            found[key] = item
    return found


def claim_by_code(code: str) -> dict[str, str] | None:
    wanted = _claim_key(code)
    return claims_by_code().get(wanted)


def claim_by_id(claim_id: str) -> dict[str, str] | None:
    wanted = (claim_id or "").strip()
    for item in list_claims():
        if item.get("claim_id") == wanted:
            return item
    return None


def save_claim(record: dict[str, str]) -> None:
    rows = list_claims()
    replaced = False
    updated: list[dict[str, str]] = []
    for item in rows:
        same_id = item.get("claim_id") and item.get("claim_id") == record.get("claim_id")
        same_code = _claim_key(item.get("spin_code", "")) == _claim_key(record.get("spin_code", ""))
        if same_id or same_code:
            updated.append({key: record.get(key, "") for key in CLAIM_COLUMNS})
            replaced = True
        else:
            updated.append(item)
    if not replaced:
        updated.append({key: record.get(key, "") for key in CLAIM_COLUMNS})
    grid = [CLAIM_COLUMNS] + [[item.get(key, "") for key in CLAIM_COLUMNS] for item in updated]
    claim_backend().write_claims(grid)
    invalidate_claim_cache("claims")
    with _grid_lock:
        _grid_cache["claims"] = (time.time(), [list(row) for row in grid])
    from app.win_status import invalidate_status_cache

    invalidate_status_cache()


def claims_configured() -> bool:
    if os.environ.get("CLAIM_DEV_FIXTURE", "").strip():
        return True
    if _backend is not None:
        return True
    return sheets.sheets_configured()
