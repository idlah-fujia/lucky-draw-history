"""Admin accounts. Owners come from ADMIN_OWNER_EMAILS; any active admin can add others."""

from __future__ import annotations

import logging
import secrets
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.claim_sheet import claim_backend, claims_configured
from app.identity import normalize_email, owner_emails
from app.passwords import hash_password, verify_password

logger = logging.getLogger(__name__)

ADMIN_COLUMNS = [
    "email",
    "name",
    "role",
    "active",
    "created_at",
    "created_by",
    "password_hash",
    "password_version",
    "reset_nonce",
    "failed_logins",
    "locked_until",
]
SGT = ZoneInfo("Asia/Singapore")
LOCK_AFTER = 5
LOCK_MINUTES = 15
CACHE_TTL_SECONDS = 10 * 60
FAIL_COOLDOWN_SECONDS = 30

_cache_lock = threading.Lock()
_cache_rows: list[dict[str, str]] | None = None
_cache_at = 0.0
_cache_failed_at = 0.0


def _now() -> str:
    return datetime.now(SGT).strftime("%Y-%m-%d %H:%M SGT")


def _parse_lock(value: str) -> datetime | None:
    text = (value or "").strip().replace(" SGT", "")
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            parsed = datetime.strptime(text[:19] if "T" in text else text, fmt)
            return parsed.replace(tzinfo=SGT)
        except ValueError:
            continue
    return None


def _row(item: dict[str, str]) -> dict[str, str]:
    row = {key: str(item.get(key, "")).strip() for key in ADMIN_COLUMNS}
    if not row.get("password_version"):
        row["password_version"] = "0"
    if not row.get("failed_logins"):
        row["failed_logins"] = "0"
    if not row.get("active"):
        row["active"] = "yes"
    return row


def reset_admin_cache() -> None:
    global _cache_rows, _cache_at, _cache_failed_at
    with _cache_lock:
        _cache_rows = None
        _cache_at = 0.0
        _cache_failed_at = 0.0


def _store_cache(rows: list[dict[str, str]]) -> None:
    global _cache_rows, _cache_at, _cache_failed_at
    with _cache_lock:
        _cache_rows = [dict(row) for row in rows]
        _cache_at = time.time()
        _cache_failed_at = 0.0


def _cached_rows() -> list[dict[str, str]] | None:
    with _cache_lock:
        if _cache_rows is None:
            return None
        return [dict(row) for row in _cache_rows]


def _cache_fresh() -> bool:
    with _cache_lock:
        if _cache_rows is None:
            return False
        return (time.time() - _cache_at) < CACHE_TTL_SECONDS


def _load_admins_from_sheet() -> list[dict[str, str]]:
    grid = claim_backend().admins_grid()
    if not grid:
        return []
    return list_admins_from_grid(grid)


def refresh_admin_cache(*, force: bool = False) -> list[dict[str, str]]:
    """Load the Admins tab into memory. Session checks use this cache only."""
    global _cache_failed_at
    if not claims_configured():
        rows = [_owner_row(email) for email in owner_emails()]
        _store_cache(rows)
        return rows
    if not force and _cache_fresh():
        cached = _cached_rows()
        if cached is not None:
            return cached
    with _cache_lock:
        failed_at = _cache_failed_at
        have_cache = _cache_rows is not None
    if not force and have_cache and failed_at and (time.time() - failed_at) < FAIL_COOLDOWN_SECONDS:
        cached = _cached_rows()
        if cached is not None:
            return cached
    try:
        seed_owners()
        rows = _load_admins_from_sheet()
    except Exception as exc:
        logger.warning("admin store read failed (%s)", exc.__class__.__name__)
        with _cache_lock:
            _cache_failed_at = time.time()
        cached = _cached_rows()
        if cached is not None:
            return cached
        return [_owner_row(email) for email in owner_emails()]
    _store_cache(rows)
    return [dict(row) for row in rows]


def list_admins() -> list[dict[str, str]]:
    return refresh_admin_cache()


def _owner_row(email: str) -> dict[str, str]:
    return _row(
        {
            "email": email,
            "name": email.split("@", 1)[0],
            "role": "owner",
            "active": "yes",
            "created_at": _now(),
            "created_by": "system",
            "password_version": "0",
            "failed_logins": "0",
        }
    )


def seed_owners() -> None:
    owners = owner_emails()
    if not owners or not claims_configured():
        return
    try:
        backend = claim_backend()
        grid = backend.admins_grid()
    except Exception as exc:
        logger.warning("admin owner seed skipped (%s)", exc.__class__.__name__)
        raise
    existing = list_admins_from_grid(grid)
    known = {row["email"] for row in existing}
    changed = False
    header = [str(cell).strip().lower() for cell in (grid[0] if grid else [])]
    if grid and header != ADMIN_COLUMNS:
        changed = True
    for email in owners:
        if email not in known:
            existing.append(_owner_row(email))
            changed = True
        else:
            for row in existing:
                if row["email"] == email and (row.get("role") != "owner" or row.get("active", "").lower() not in {"yes", "true", "1", "active"}):
                    row["role"] = "owner"
                    row["active"] = "yes"
                    changed = True
    if changed or not grid:
        write_admins(existing)
    else:
        _store_cache(existing)


def list_admins_from_grid(grid: list[list[str]]) -> list[dict[str, str]]:
    if not grid:
        return []
    header = [str(cell).strip().lower() for cell in grid[0]]
    rows = []
    for raw in grid[1:]:
        item = {header[i]: (raw[i] if i < len(raw) else "") for i in range(len(header))}
        email = normalize_email(item.get("email", ""))
        if email:
            item["email"] = email
            rows.append(_row(item))
    return rows


def write_admins(rows: list[dict[str, str]]) -> None:
    normalized = [_row(row) for row in rows]
    grid = [ADMIN_COLUMNS] + [[row.get(key, "") for key in ADMIN_COLUMNS] for row in normalized]
    claim_backend().write_admins(grid)
    _store_cache(normalized)


def find_admin(email: str) -> dict[str, str] | None:
    wanted = normalize_email(email)
    for row in list_admins():
        if row.get("email") == wanted:
            return row
    return None


def active_admin(email: str) -> dict[str, str] | None:
    row = find_admin(email)
    if row and row.get("active", "").lower() in {"yes", "true", "1", "active"}:
        return row
    return None


def public_admin(row: dict[str, str]) -> dict[str, str]:
    return {
        "email": row.get("email", ""),
        "name": row.get("name", ""),
        "role": row.get("role", ""),
        "active": row.get("active", ""),
        "created_at": row.get("created_at", ""),
        "created_by": row.get("created_by", ""),
        "has_password": "yes" if row.get("password_hash") else "no",
        "owner": "yes" if row.get("email") in owner_emails() else "no",
    }


def list_public_admins() -> list[dict[str, str]]:
    return [public_admin(row) for row in list_admins()]


def add_admin(*, email: str, name: str, role: str = "admin", created_by: str) -> dict[str, str]:
    email = normalize_email(email)
    if not email or "@" not in email:
        raise ValueError("Enter an email address.")
    if role not in ("owner", "admin"):
        role = "admin"
    if email in owner_emails():
        role = "owner"
    rows = list_admins()
    if any(row["email"] == email for row in rows):
        raise ValueError("That admin is already on the list.")
    record = _row(
        {
            "email": email,
            "name": (name or email.split("@", 1)[0]).strip(),
            "role": role,
            "active": "yes",
            "created_at": _now(),
            "created_by": created_by,
            "password_version": "0",
            "failed_logins": "0",
        }
    )
    rows.append(record)
    write_admins(rows)
    return record


def set_admin_active(email: str, active: bool) -> None:
    email = normalize_email(email)
    rows = list_admins()
    found = False
    for row in rows:
        if row["email"] == email:
            if email in owner_emails() and not active:
                raise ValueError("An owner account cannot be disabled.")
            row["active"] = "yes" if active else "no"
            found = True
    if not found:
        raise ValueError("That admin was not found.")
    write_admins(rows)


def set_admin_role(email: str, role: str) -> None:
    if role not in ("owner", "admin"):
        raise ValueError("Role must be owner or admin.")
    email = normalize_email(email)
    rows = list_admins()
    found = False
    for row in rows:
        if row["email"] == email:
            if email in owner_emails() and role != "owner":
                raise ValueError("The seeded owner must stay an owner.")
            row["role"] = role
            found = True
    if not found:
        raise ValueError("That admin was not found.")
    write_admins(rows)


def remove_admin(email: str) -> None:
    email = normalize_email(email)
    if email in owner_emails():
        raise ValueError("An owner account cannot be removed.")
    rows = [row for row in list_admins() if row["email"] != email]
    write_admins(rows)


def _update_row(email: str, **changes: str) -> dict[str, str]:
    email = normalize_email(email)
    rows = list_admins()
    updated = None
    for row in rows:
        if row["email"] == email:
            row.update({key: str(value) for key, value in changes.items()})
            updated = row
    if updated is None:
        raise ValueError("That admin was not found.")
    write_admins(rows)
    return updated


def is_locked(row: dict[str, str]) -> bool:
    until = _parse_lock(row.get("locked_until", ""))
    if until is None:
        return False
    return until > datetime.now(SGT)


def record_login_failure(email: str) -> dict[str, str] | None:
    row = find_admin(email)
    if row is None:
        return None
    try:
        failures = int(row.get("failed_logins") or "0")
    except ValueError:
        failures = 0
    failures += 1
    changes = {"failed_logins": str(failures)}
    locked = False
    if failures >= LOCK_AFTER:
        until = datetime.now(SGT) + timedelta(minutes=LOCK_MINUTES)
        changes["locked_until"] = until.strftime("%Y-%m-%d %H:%M SGT")
        locked = True
    updated = _update_row(email, **changes)
    updated["just_locked"] = "yes" if locked else "no"
    return updated


def record_login_success(email: str) -> None:
    _update_row(email, failed_logins="0", locked_until="")


def issue_reset_nonce(email: str) -> str:
    nonce = secrets.token_hex(16)
    _update_row(email, reset_nonce=nonce)
    return nonce


def set_password(email: str, password: str) -> dict[str, str]:
    row = active_admin(email)
    if row is None:
        raise ValueError("That account cannot set a password.")
    version = 0
    try:
        version = int(row.get("password_version") or "0")
    except ValueError:
        version = 0
    return _update_row(
        email,
        password_hash=hash_password(password),
        password_version=str(version + 1),
        reset_nonce="",
        failed_logins="0",
        locked_until="",
    )


def password_matches(row: dict[str, str], password: str) -> bool:
    return verify_password(password, row.get("password_hash", ""))
