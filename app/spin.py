"""Read Sure-Win Spin wins from the spin site's Google Sheet.

Only the Entries tab is a winner source. The Events tab is read so labels
can use the same names and dates as the rest of this app. users, KioskQr,
and Settings are not read. Missing credentials skip this source. A failed
read returns no spin rows and leaves the other sources alone.
"""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any, Callable

from app.phones import phone_tokens
from app.refresh import (
    EVENT_LABELS,
    EVENT_ORDER,
    canon_firm,
    clean_str,
    extract_sg_phones,
    format_phone_full,
    parse_prize_value,
)
from app import sheets

logger = logging.getLogger(__name__)

GetGrid = Callable[[str], list[list[str]]]

ENTRIES_RANGE = "Entries!A1:AZ"
EVENTS_RANGE = "Events!A1:Z"

_TEST_EVENT = re.compile(r"test", re.I)
_EVENT_CODE = re.compile(r"\b((?:RF|HF)\d{1,2}V?)\b", re.I)
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_SKIP_STATUS = {"voided", "spam", "duplicate", "not_attended", "submitted"}


def _header_map(header: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for index, name in enumerate(header):
        key = clean_str(name).lower()
        if key and key not in out:
            out[key] = index
    return out


def _cell(row: list[str], columns: dict[str, int], name: str) -> str:
    index = columns.get(name)
    if index is None or index >= len(row):
        return ""
    return clean_str(row[index])


def _digits(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) >= 10 and digits.startswith("65"):
        digits = digits[-8:]
    return digits


def is_fake_test_number(value: Any) -> bool:
    """True for placeholder mobiles in the 8000xxxx block."""
    for token in phone_tokens(str(value or "")) or []:
        if token.startswith("8000"):
            return True
    digits = _digits(clean_str(value))
    return len(digits) == 8 and digits.startswith("8000")


def is_test_event(*parts: Any) -> bool:
    blob = " ".join(clean_str(part) for part in parts if part is not None)
    return bool(blob and _TEST_EVENT.search(blob))


def _parse_iso(value: str) -> date | None:
    text = clean_str(value)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return None
    try:
        year, month, day = (int(part) for part in text.split("-"))
        return date(year, month, day)
    except ValueError:
        return None


def format_history_range(starts: str, ends: str = "") -> str:
    """Date span in the same style as the other history event labels."""
    start = _parse_iso(starts)
    end = _parse_iso(ends) or start
    if start is None or end is None:
        return ""
    if end < start:
        start, end = end, start
    start_month = _MONTHS[start.month - 1]
    end_month = _MONTHS[end.month - 1]
    if start == end:
        return f"{start.day} {start_month} {start.year}"
    if start.year == end.year and start.month == end.month:
        return f"{start.day}\u2013{end.day} {start_month} {start.year}"
    if start.year == end.year:
        return f"{start.day} {start_month}\u2013{end.day} {end_month} {start.year}"
    return f"{start.day} {start_month} {start.year}\u2013{end.day} {end_month} {end.year}"


def parse_events_grid(grid: list[list[str]]) -> dict[str, dict[str, str]]:
    if not grid:
        return {}
    columns = _header_map(grid[0])
    events: dict[str, dict[str, str]] = {}
    for row in grid[1:]:
        slug = _cell(row, columns, "slug")
        if not slug or slug.lower() == "slug":
            continue
        starts = _cell(row, columns, "starts") or _cell(row, columns, "date")
        ends = _cell(row, columns, "ends") or starts
        events[slug] = {
            "slug": slug,
            "name": _cell(row, columns, "name") or slug,
            "edition": _cell(row, columns, "edition"),
            "starts": starts,
            "ends": ends,
            "renocode_code": _cell(row, columns, "renocode_code").upper(),
        }
    return events


def _event_code(entry: dict[str, str], meta: dict[str, str]) -> str:
    code = clean_str(meta.get("renocode_code")).upper()
    if code:
        return code
    blob = " ".join(
        [
            entry.get("event_name", ""),
            entry.get("event_edition", ""),
            entry.get("event_slug", ""),
            meta.get("name", ""),
            meta.get("edition", ""),
        ]
    )
    match = _EVENT_CODE.search(blob)
    if match:
        return match.group(1).upper()
    return ""


def spin_event_label(entry: dict[str, str], meta: dict[str, str] | None = None) -> tuple[str, str]:
    meta = meta or {}
    code = _event_code(entry, meta)
    starts = meta.get("starts") or ""
    ends = meta.get("ends") or starts
    range_label = format_history_range(starts, ends)
    if not range_label:
        range_label = format_history_range(entry.get("event_date", ""), entry.get("event_date", ""))
    if code and code in EVENT_LABELS:
        return EVENT_LABELS[code], code
    if code and range_label:
        return f"{code} ({range_label})", code
    name = clean_str(entry.get("event_name") or meta.get("name") or entry.get("event_slug") or "Sure-Win Spin")
    edition = clean_str(entry.get("event_edition") or meta.get("edition"))
    if range_label:
        return f"{name} ({range_label})", code or clean_str(entry.get("event_slug"))
    if edition:
        return f"{name} ({edition})", code or clean_str(entry.get("event_slug"))
    return name, code or clean_str(entry.get("event_slug"))


def _completed_spin(entry: dict[str, str]) -> bool:
    status = entry.get("status", "").lower()
    if status in _SKIP_STATUS:
        return False
    if entry.get("voided_at") or entry.get("spam_at"):
        return False
    prize = entry.get("prize_label") or entry.get("prize_id")
    if not prize:
        return False
    if entry.get("spun_at"):
        return True
    return status in {"spun", "verified"}


def entry_from_row(row: list[str], columns: dict[str, int]) -> dict[str, str]:
    keys = (
        "id",
        "status",
        "event_slug",
        "event_name",
        "event_edition",
        "event_date",
        "homeowner_name",
        "homeowner_phone",
        "designer_name",
        "designer_phone",
        "id_company",
        "prize_id",
        "prize_label",
        "spun_at",
        "voided_at",
        "spam_at",
    )
    return {key: _cell(row, columns, key) for key in keys}


def spin_entry_to_winner(entry: dict[str, str], events: dict[str, dict[str, str]]) -> dict[str, str] | None:
    meta = events.get(entry.get("event_slug", ""), {})
    if is_test_event(
        entry.get("event_name"),
        entry.get("event_slug"),
        entry.get("event_edition"),
        meta.get("name"),
        meta.get("edition"),
        meta.get("slug"),
    ):
        return None
    if is_fake_test_number(entry.get("homeowner_phone")) or is_fake_test_number(entry.get("designer_phone")):
        return None
    if not _completed_spin(entry):
        return None
    event, event_code = spin_event_label(entry, meta)
    firm = canon_firm(entry.get("id_company"))
    designer = clean_str(entry.get("designer_name"))
    ho_phones = extract_sg_phones(entry.get("homeowner_phone"))
    prize = clean_str(entry.get("prize_label") or entry.get("prize_id"))
    return {
        "event_code": event_code,
        "event": event,
        "firm": firm,
        "id_number": format_phone_full(entry.get("designer_phone")),
        "homeowner": clean_str(entry.get("homeowner_name")),
        "homeowner_number": format_phone_full(entry.get("homeowner_phone"), ho_phones),
        "item_won": prize,
        "_source": f"spin:{entry.get('id') or ''}",
        "_designer_internal": designer,
    }


def winners_from_grids(
    entries_grid: list[list[str]],
    events_grid: list[list[str]] | None = None,
) -> tuple[list[dict[str, str]], dict[str, int]]:
    stats = {"read": 0, "kept": 0, "excluded": 0}
    if not entries_grid:
        return [], stats
    columns = _header_map(entries_grid[0])
    if "homeowner_phone" not in columns or ("prize_label" not in columns and "prize_id" not in columns):
        logger.warning("spin Entries header is missing winner columns")
        return [], stats
    events = parse_events_grid(events_grid or [])
    winners: list[dict[str, str]] = []
    for row in entries_grid[1:]:
        if not any(clean_str(cell) for cell in row):
            continue
        stats["read"] += 1
        mapped = spin_entry_to_winner(entry_from_row(row, columns), events)
        if mapped is None:
            stats["excluded"] += 1
            continue
        winners.append(mapped)
        stats["kept"] += 1
    return winners, stats


def _phone_keys(value: str) -> set[str]:
    tokens = phone_tokens(value)
    if tokens:
        return tokens
    digits = _digits(value)
    return {digits} if len(digits) == 8 else set()


def _event_keys(entry: dict[str, str]) -> set[str]:
    keys = set()
    code = clean_str(entry.get("event_code")).upper()
    if code:
        keys.add(code)
        label = EVENT_LABELS.get(code)
        if label:
            keys.add(label)
    event = clean_str(entry.get("event"))
    if event:
        keys.add(event)
    return keys


def merge_spin_entries(
    existing: list[dict[str, str]],
    spin_rows: list[dict[str, str]],
) -> tuple[list[dict[str, str]], int]:
    """Keep Renocode rows when the same event and phone pair is already listed."""
    renocode_keys: set[tuple[str, str, str]] = set()
    for entry in existing:
        source = str(entry.get("_source") or "")
        if not source.startswith("rc:"):
            continue
        homeowners = _phone_keys(entry.get("homeowner_number", ""))
        designers = _phone_keys(entry.get("id_number", ""))
        if not homeowners or not designers:
            continue
        for event_key in _event_keys(entry):
            for homeowner in homeowners:
                for designer in designers:
                    renocode_keys.add((event_key, homeowner, designer))

    kept: list[dict[str, str]] = []
    overlap = 0
    for row in spin_rows:
        homeowners = _phone_keys(row.get("homeowner_number", ""))
        designers = _phone_keys(row.get("id_number", ""))
        matched = False
        if homeowners and designers:
            for event_key in _event_keys(row):
                for homeowner in homeowners:
                    for designer in designers:
                        if (event_key, homeowner, designer) in renocode_keys:
                            matched = True
                            break
                    if matched:
                        break
                if matched:
                    break
        if matched:
            overlap += 1
            continue
        kept.append(row)
    return existing + kept, overlap


def sort_winner_entries(entries: list[dict[str, str]]) -> list[dict[str, str]]:
    order_map = {code: index for index, code in enumerate(EVENT_ORDER)}
    return sorted(
        entries,
        key=lambda entry: (
            order_map.get(entry.get("event_code", ""), 999),
            clean_str(entry.get("firm")).lower(),
            clean_str(entry.get("homeowner")).lower(),
        ),
    )


def public_winner_row(entry: dict[str, str]) -> dict[str, str]:
    prize = clean_str(entry.get("item_won"))
    return {
        "event": entry.get("event", ""),
        "id_firm": entry.get("firm", ""),
        "designer_name": entry.get("_designer_internal", ""),
        "id_number": entry.get("id_number", ""),
        "homeowner": entry.get("homeowner", ""),
        "homeowner_number": entry.get("homeowner_number", ""),
        "item_won": prize,
        "prize_value": parse_prize_value(prize),
        "win_id": entry.get("_source", ""),
    }


def load_spin_winners(get_grid: GetGrid | None = None) -> tuple[list[dict[str, str]], dict[str, int]]:
    empty = {"read": 0, "kept": 0, "excluded": 0, "overlap": 0}
    if get_grid is None:
        if not sheets.sheets_configured():
            logger.info("spin sheet skipped; credentials are not set")
            return [], empty
        get_grid = sheets.get_values
    try:
        entries_grid = get_grid(ENTRIES_RANGE)
    except Exception as exc:
        logger.warning("spin sheet read failed (%s)", exc.__class__.__name__)
        return [], empty
    events_grid: list[list[str]] = []
    try:
        events_grid = get_grid(EVENTS_RANGE)
    except Exception as exc:
        logger.warning("spin Events tab read failed (%s)", exc.__class__.__name__)
    winners, stats = winners_from_grids(entries_grid, events_grid)
    stats["overlap"] = 0
    logger.info(
        "spin rows read=%s kept=%s excluded=%s",
        stats["read"],
        stats["kept"],
        stats["excluded"],
    )
    return winners, stats
