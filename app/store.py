"""In-memory winner cache. A failed pull keeps the previous rows."""

from __future__ import annotations

import logging
import os
import re
import threading
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.refresh import load_all

logger = logging.getLogger(__name__)

SGT = ZoneInfo("Asia/Singapore")
DEFAULT_INTERVAL = 600
REFRESH_HOUR = 19
REFRESH_WEEKDAY = 0  # Monday
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_RANGE = re.compile(r"\((\d{1,2})(?:\s+([A-Za-z]{3}))?\s*[-\u2013]\s*(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})\)")
_SINGLE = re.compile(r"\((\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})\)")


def event_days_from_names(names) -> set[date]:
    """Event days plus the day after each event, parsed from names like 'RF33 (27-28 Nov 2026)'."""
    days: set[date] = set()
    for name in names:
        name = name or ""
        try:
            m = _RANGE.search(name)
            if m:
                d1, m1, d2, m2, yr = m.groups()
                end = date(int(yr), _MONTHS[m2.lower()], int(d2))
                start_month = _MONTHS[(m1 or m2).lower()]
                start_year = int(yr) - (1 if start_month > end.month else 0)
                start = date(start_year, start_month, int(d1))
            else:
                m = _SINGLE.search(name)
                if not m:
                    continue
                start = end = date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
        except (KeyError, ValueError):
            continue
        if (end - start).days > 14:
            continue
        day = start
        while day <= end + timedelta(days=1):
            days.add(day)
            day += timedelta(days=1)
    return days


def next_monday_refresh(now: datetime | None = None) -> datetime:
    """Next Monday 19:00 Asia/Singapore strictly after `now`."""
    local = (now or datetime.now(SGT)).astimezone(SGT)
    days_ahead = (REFRESH_WEEKDAY - local.weekday()) % 7
    candidate = datetime.combine(local.date() + timedelta(days=days_ahead), time(REFRESH_HOUR), SGT)
    if candidate <= local:
        candidate += timedelta(days=7)
    return candidate


def last_monday_refresh(now: datetime | None = None) -> datetime:
    """Most recent Monday 19:00 Asia/Singapore that is not in the future."""
    return next_monday_refresh(now) - timedelta(days=7)


def seconds_until_next_monday_refresh(now: datetime | None = None) -> float:
    local = (now or datetime.now(SGT)).astimezone(SGT)
    wait = (next_monday_refresh(local) - local).total_seconds()
    return max(0.0, wait)


def latest_due_slot(days: set[date], now: datetime) -> datetime | None:
    """Most recent Monday 19:00 SGT slot that is not in the future.

    `days` is unused; it remains so older callers keep working.
    """
    del days
    return last_monday_refresh(now)


def _load_event_days() -> set[date]:
    from app import sb
    rows = sb.get("events?select=name")
    return event_days_from_names(row.get("name") for row in rows)


def format_sgt(moment: datetime | None) -> str:
    if moment is None:
        return "not yet"
    local = moment.astimezone(SGT)
    hour = local.strftime("%I").lstrip("0") or "12"
    clock = local.strftime(f"%d %b %Y, {hour}:%M %p").replace("AM", "am").replace("PM", "pm")
    return f"{clock} SGT"


class WinnerStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.rows: list[dict[str, str]] = []
        self.updated_at: datetime | None = None
        self.last_error: str | None = None
        self.loaded = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._refresh_lock = threading.Lock()
        self.refreshing = False
        self.event_days: set[date] = set()

    def snapshot(self) -> tuple[list[dict[str, str]], datetime | None, str | None, bool]:
        with self._lock:
            return list(self.rows), self.updated_at, self.last_error, self.loaded

    def set_rows(self, rows: list[dict[str, str]], updated_at: datetime | None = None) -> None:
        with self._lock:
            self.rows = [dict(row) for row in rows]
            self.updated_at = updated_at or datetime.now(SGT)
            self.last_error = None
            self.loaded = True

    def refresh(self) -> bool:
        with self._refresh_lock:
            with self._lock:
                self.refreshing = True
            try:
                try:
                    rows = load_all()
                except Exception as exc:
                    logger.exception("refresh failed")
                    with self._lock:
                        self.last_error = exc.__class__.__name__
                    return False
                try:
                    days = _load_event_days()
                except Exception:
                    logger.warning("could not load event days; keeping previous schedule")
                    days = None
                row_days = event_days_from_names(row.get("event") for row in rows)
                with self._lock:
                    if days is not None:
                        self.event_days = days | row_days
                    else:
                        self.event_days = set(self.event_days) | row_days
                    self.rows = rows
                    self.updated_at = datetime.now(SGT)
                    self.last_error = None
                    self.loaded = True
                return True
            finally:
                with self._lock:
                    self.refreshing = False

    def refresh_in_background(self) -> None:
        thread = threading.Thread(target=self.refresh, name="winner-refresh-now", daemon=True)
        thread.start()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="winner-refresh", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2)

    def _interval(self) -> float:
        raw = os.environ.get("REFRESH_INTERVAL_SECONDS", str(DEFAULT_INTERVAL))
        try:
            return max(1.0, float(raw))
        except ValueError:
            return float(DEFAULT_INTERVAL)

    def due(self, now: datetime | None = None) -> bool:
        with self._lock:
            updated, loaded = self.updated_at, self.loaded
        if not loaded or updated is None:
            return True
        slot = last_monday_refresh(now or datetime.now(SGT))
        return updated < slot

    def _loop(self) -> None:
        # Load once at startup (the free instance keeps data only in memory).
        # Pages keep serving the last snapshot while this pull runs.
        if self.due():
            self.refresh()
        if os.environ.get("REFRESH_INTERVAL_SECONDS"):
            while not self._stop.wait(self._interval()):
                self.refresh()
            return
        while not self._stop.is_set():
            wait = seconds_until_next_monday_refresh()
            if self._stop.wait(wait):
                return
            self.refresh()


store = WinnerStore()
