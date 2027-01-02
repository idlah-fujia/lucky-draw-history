"""Shared sign-in lifetime: 24 hours absolute, 60 minutes idle by default."""

from __future__ import annotations

import os
import time

DEFAULT_MAX_AGE_HOURS = 24
DEFAULT_IDLE_MINUTES = 60


def now() -> int:
    return int(time.time())


def _positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    if value <= 0:
        return default
    return value


def session_max_age_hours() -> int:
    return _positive_int("SESSION_MAX_AGE_HOURS", DEFAULT_MAX_AGE_HOURS)


def session_idle_minutes() -> int:
    return _positive_int("SESSION_IDLE_MINUTES", DEFAULT_IDLE_MINUTES)


def session_max_age_seconds() -> int:
    return session_max_age_hours() * 60 * 60


def session_idle_seconds() -> int:
    return session_idle_minutes() * 60


def remaining_cookie_age(issued_at: int, at: int | None = None) -> int:
    stamp = now() if at is None else int(at)
    left = int(issued_at) + session_max_age_seconds() - stamp
    if left <= 0:
        return 0
    return min(left, session_max_age_seconds())


def expiry_reason(issued_at: int, last_activity: int, at: int | None = None) -> str:
    stamp = now() if at is None else int(at)
    if stamp - int(issued_at) >= session_max_age_seconds():
        return "expired"
    if stamp - int(last_activity) >= session_idle_seconds():
        return "idle"
    return ""


def expiry_notice(reason: str) -> str:
    kind = (reason or "").strip().lower()
    if kind == "idle":
        minutes = session_idle_minutes()
        if minutes == 60:
            return "You were signed out after 1 hour of inactivity."
        if minutes % 60 == 0:
            hours = minutes // 60
            unit = "hour" if hours == 1 else "hours"
            return f"You were signed out after {hours} {unit} of inactivity."
        unit = "minute" if minutes == 1 else "minutes"
        return f"You were signed out after {minutes} {unit} of inactivity."
    if kind in {"expired", "legacy"}:
        hours = session_max_age_hours()
        unit = "hour" if hours == 1 else "hours"
        return f"Your sign-in expired after {hours} {unit}. Please sign in again."
    return ""
