"""Activity log for designers, admins, and the system. Sheets failures never raise."""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from app.claim_sheet import claim_backend, claims_configured
from app.identity import mask_phone, normalize_email
from app.ratelimit import client_ip
from app.session import signing_secret

logger = logging.getLogger(__name__)

SGT = ZoneInfo("Asia/Singapore")
ACTIVITY_COLUMNS = [
    "timestamp",
    "actor_type",
    "actor_email",
    "action",
    "target",
    "result",
    "ip",
    "detail",
]
PAGE_SIZE = 50
_PHONE = re.compile(r"(?:\+?65[\s-]?)?[89]\d{3}[\s-]?\d{4}")
_SECRETISH = re.compile(
    r"(password|passwd|token|otp|code is |set-password|Bearer )",
    re.IGNORECASE,
)


def _now() -> str:
    return datetime.now(SGT).isoformat(timespec="seconds")


def hash_ip(value: str) -> str:
    text = (value or "").strip() or "unknown"
    digest = hashlib.sha256(f"{signing_secret()}:{text}".encode("utf-8")).hexdigest()
    return digest[:12]


def _clean_detail(detail: str) -> str:
    text = " ".join((detail or "").split())
    text = _PHONE.sub(lambda match: mask_phone(match.group(0)), text)
    if _SECRETISH.search(text):
        return "redacted"
    return text[:180]


def _clean_target(target: str) -> str:
    text = " ".join((target or "").split())
    text = _PHONE.sub(lambda match: mask_phone(match.group(0)), text)
    return text[:80]


def log_activity(
    *,
    actor_type: str,
    actor_email: str = "",
    action: str,
    target: str = "",
    result: str = "ok",
    ip: str = "",
    detail: str = "",
    request=None,
) -> None:
    try:
        if request is not None and not ip:
            ip = client_ip(request)
        row = {
            "timestamp": _now(),
            "actor_type": actor_type if actor_type in {"designer", "admin", "system"} else "system",
            "actor_email": normalize_email(actor_email),
            "action": (action or "")[:60],
            "target": _clean_target(target),
            "result": result if result in {"ok", "failed", "blocked"} else "ok",
            "ip": hash_ip(ip),
            "detail": _clean_detail(detail),
        }
        if not claims_configured():
            return
        claim_backend().append_activity([row.get(key, "") for key in ACTIVITY_COLUMNS])
    except Exception as exc:
        logger.warning("activity log write failed (%s)", exc.__class__.__name__)


def _rows_from_grid(grid: list[list[str]]) -> list[dict[str, str]]:
    if not grid:
        return []
    header = [str(cell).strip().lower() for cell in grid[0]]
    rows = []
    for raw in grid[1:]:
        if not any(str(cell).strip() for cell in raw):
            continue
        item = {header[i]: (raw[i] if i < len(raw) else "") for i in range(len(header))}
        rows.append({key: str(item.get(key, "")).strip() for key in ACTIVITY_COLUMNS})
    return rows


def list_activity() -> list[dict[str, str]]:
    if not claims_configured():
        return []
    try:
        grid = claim_backend().activity_grid()
    except Exception as exc:
        logger.warning("activity log read failed (%s)", exc.__class__.__name__)
        return []
    return _rows_from_grid(grid)


def filter_activity(
    rows: list[dict[str, str]],
    *,
    actor_email: str = "",
    actor_type: str = "",
    action: str = "",
    date_from: str = "",
    date_to: str = "",
) -> list[dict[str, str]]:
    email = normalize_email(actor_email)
    wanted_type = (actor_type or "").strip().lower()
    wanted_action = (action or "").strip().lower()
    start = (date_from or "").strip()
    end = (date_to or "").strip()
    chosen = []
    for row in rows:
        if email and email not in row.get("actor_email", ""):
            continue
        if wanted_type and row.get("actor_type", "").lower() != wanted_type:
            continue
        if wanted_action and wanted_action not in row.get("action", "").lower():
            continue
        stamp = row.get("timestamp", "")[:10]
        if start and stamp and stamp < start:
            continue
        if end and stamp and stamp > end:
            continue
        chosen.append(row)
    chosen.sort(key=lambda row: row.get("timestamp", ""), reverse=True)
    return chosen


def paginate(rows: list[dict[str, str]], page: int) -> tuple[list[dict[str, str]], int, int]:
    total = len(rows)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    current = min(max(page, 1), pages)
    start = (current - 1) * PAGE_SIZE
    return rows[start : start + PAGE_SIZE], current, pages


def activity_csv(rows: list[dict[str, str]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(ACTIVITY_COLUMNS)
    for row in rows:
        writer.writerow([row.get(key, "") for key in ACTIVITY_COLUMNS])
    return buffer.getvalue()
