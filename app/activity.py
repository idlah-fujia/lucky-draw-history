"""Activity log for designers, admins, and the system. Sheets failures never raise."""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import random
import re
import threading
from collections import deque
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
QUEUE_LIMIT = 2000
FLUSH_ROWS = 20
FLUSH_SECONDS = 3.0

_queue_lock = threading.Lock()
_queue: deque[list[str]] = deque()
_wake = threading.Event()
_stop = threading.Event()
_worker: threading.Thread | None = None
_flush_failures = 0
_io_lock = threading.Lock()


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
        _enqueue([row.get(key, "") for key in ACTIVITY_COLUMNS])
    except Exception as exc:
        logger.warning("activity log write failed (%s)", exc.__class__.__name__)


def _enqueue(row: list[str]) -> None:
    with _queue_lock:
        if len(_queue) >= QUEUE_LIMIT:
            logger.warning("activity queue full; dropping newest row")
            return
        _queue.append(list(row))
        pending = len(_queue)
    if pending >= FLUSH_ROWS:
        _wake.set()


def pending_activity_rows() -> list[list[str]]:
    with _queue_lock:
        return [list(row) for row in _queue]


def _take_batch() -> list[list[str]]:
    with _queue_lock:
        batch: list[list[str]] = []
        while _queue and len(batch) < max(FLUSH_ROWS, 1) * 5:
            batch.append(_queue.popleft())
        return batch


def _requeue(batch: list[list[str]]) -> None:
    with _queue_lock:
        for row in reversed(batch):
            if len(_queue) >= QUEUE_LIMIT:
                logger.warning("activity queue full during retry; dropping row")
                break
            _queue.appendleft(row)


def flush_activity() -> bool:
    """Write queued rows in one append. Returns False when the write failed."""
    global _flush_failures
    batch = _take_batch()
    if not batch:
        return True
    try:
        with _io_lock:
            backend = claim_backend()
            append_rows = getattr(backend, "append_activity_rows", None)
            if callable(append_rows):
                append_rows(batch)
            else:
                for row in batch:
                    backend.append_activity(row)
        _flush_failures = 0
        return True
    except Exception as exc:
        status = getattr(exc, "status", 0) or 0
        _flush_failures += 1
        logger.warning("activity log write failed status=%s (%s)", status, exc.__class__.__name__)
        _requeue(batch)
        return False


def _backoff_seconds() -> float:
    delay = min(30.0, 0.5 * (2 ** min(_flush_failures, 6)))
    return delay + random.uniform(0, delay * 0.25)


def _worker_loop() -> None:
    while not _stop.is_set():
        _wake.wait(FLUSH_SECONDS)
        _wake.clear()
        if _stop.is_set() and not pending_activity_rows():
            return
        ok = flush_activity()
        while pending_activity_rows() and ok and not _stop.is_set():
            ok = flush_activity()
        if not ok:
            _stop.wait(_backoff_seconds())
    while pending_activity_rows():
        if not flush_activity():
            break


def start_activity_worker() -> None:
    global _worker
    if _worker and _worker.is_alive():
        return
    _stop.clear()
    _wake.clear()
    _worker = threading.Thread(target=_worker_loop, name="activity-flush", daemon=True)
    _worker.start()


def stop_activity_worker() -> None:
    _stop.set()
    _wake.set()
    thread = _worker
    if thread and thread.is_alive() and thread is not threading.current_thread():
        thread.join(timeout=2)
    flush_activity()


def reset_activity_queue() -> None:
    global _flush_failures
    with _queue_lock:
        _queue.clear()
    _flush_failures = 0
    _wake.clear()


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
    with _io_lock:
        try:
            grid = claim_backend().activity_grid()
        except Exception as exc:
            logger.warning("activity log read failed (%s)", exc.__class__.__name__)
            grid = []
        pending = pending_activity_rows()
    rows = _rows_from_grid(grid)
    if pending:
        rows.extend(_rows_from_grid([ACTIVITY_COLUMNS] + pending))
    return rows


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
