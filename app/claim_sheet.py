"""Claims tab access. Entries and Events stay read-only; only Claims is written."""

from __future__ import annotations

import json
import logging
import os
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
        from app.activity import ACTIVITY_COLUMNS

        if not self.activity:
            self.activity = [list(ACTIVITY_COLUMNS)]
        elif [str(cell).strip().lower() for cell in self.activity[0]] != ACTIVITY_COLUMNS:
            self.activity[0] = list(ACTIVITY_COLUMNS)
        self.activity.append(list(row))


class FileClaimBackend(MemoryClaimBackend):
    """Local JSON fixture for screenshots and development. Not used in production."""

    def __init__(self, path: Path) -> None:
        self.path = path
        payload = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        super().__init__(payload.get("entries") or [], payload.get("events") or [], payload.get("claims") or [])
        self.admins = payload.get("admins") or []
        self.activity = payload.get("activity") or []

    def _persist(self) -> None:
        payload = {
            "entries": self.entries,
            "events": self.events,
            "claims": self.claims,
            "admins": self.admins,
            "activity": self.activity,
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


class GoogleClaimBackend(ClaimBackend):
    def entries_grid(self) -> list[list[str]]:
        return sheets.get_values(ENTRIES_RANGE)

    def events_grid(self) -> list[list[str]]:
        return sheets.get_values(EVENTS_RANGE)

    def claims_grid(self) -> list[list[str]]:
        sheets.ensure_claims_tab()
        try:
            return sheets.get_values(CLAIMS_RANGE)
        except sheets.SheetsError as exc:
            if exc.status == 400:
                sheets.ensure_claims_tab()
                return sheets.get_values(CLAIMS_RANGE)
            raise

    def write_claims(self, grid: list[list[str]]) -> None:
        sheets.ensure_claims_tab()
        sheets.put_claims_values(grid)

    def admins_grid(self) -> list[list[str]]:
        sheets.ensure_tab("Admins")
        try:
            return sheets.get_values("Admins!A1:Z")
        except sheets.SheetsError as exc:
            if exc.status == 400:
                sheets.ensure_tab("Admins")
                return sheets.get_values("Admins!A1:Z")
            raise

    def write_admins(self, grid: list[list[str]]) -> None:
        sheets.ensure_tab("Admins")
        sheets.put_tab_values("Admins", grid)

    def activity_grid(self) -> list[list[str]]:
        sheets.ensure_tab("Activity")
        try:
            grid = sheets.get_values("Activity!A1:Z")
        except sheets.SheetsError as exc:
            if exc.status == 400:
                sheets.ensure_tab("Activity")
                grid = sheets.get_values("Activity!A1:Z")
            else:
                raise
        from app.activity import ACTIVITY_COLUMNS

        if not grid:
            sheets.put_tab_values("Activity", [ACTIVITY_COLUMNS])
            return [ACTIVITY_COLUMNS]
        header = [str(cell).strip().lower() for cell in grid[0]]
        if header != ACTIVITY_COLUMNS:
            sheets.put_tab_values("Activity", [ACTIVITY_COLUMNS] + grid[1:])
            return [ACTIVITY_COLUMNS] + grid[1:]
        return grid

    def append_activity(self, row: list[str]) -> None:
        from app.activity import ACTIVITY_COLUMNS

        grid = self.activity_grid()
        if not grid:
            sheets.put_tab_values("Activity", [ACTIVITY_COLUMNS, row])
            return
        sheets.append_tab_values("Activity", [row])


def reset_claim_backend() -> None:
    global _backend
    _backend = None


def set_claim_backend(backend: ClaimBackend | None) -> None:
    global _backend
    _backend = backend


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
    grid = backend.entries_grid()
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


def find_entry_by_code(code: str) -> dict[str, str] | None:
    backend = claim_backend()
    grid = backend.entries_grid()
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
    events = parse_events_grid(claim_backend().events_grid())
    return events.get(entry.get("event_slug", ""), {})


def _claim_from_row(row: list[str], columns: dict[str, int]) -> dict[str, str]:
    return {key: _cell(row, columns, key) for key in CLAIM_COLUMNS}


def list_claims() -> list[dict[str, str]]:
    grid = claim_backend().claims_grid()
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


def claim_by_code(code: str) -> dict[str, str] | None:
    wanted = "".join((code or "").split()).upper()
    found = None
    for item in list_claims():
        if "".join(item.get("spin_code", "").split()).upper() == wanted:
            found = item
    return found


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
        same_code = "".join(item.get("spin_code", "").split()).upper() == "".join(record.get("spin_code", "").split()).upper()
        if same_id or same_code:
            updated.append({key: record.get(key, "") for key in CLAIM_COLUMNS})
            replaced = True
        else:
            updated.append(item)
    if not replaced:
        updated.append({key: record.get(key, "") for key in CLAIM_COLUMNS})
    grid = [CLAIM_COLUMNS] + [[item.get(key, "") for key in CLAIM_COLUMNS] for item in updated]
    claim_backend().write_claims(grid)


def claims_configured() -> bool:
    if os.environ.get("CLAIM_DEV_FIXTURE", "").strip():
        return True
    if _backend is not None:
        return True
    return sheets.sheets_configured()
