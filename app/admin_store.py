"""Admin accounts. Owners come from ADMIN_OWNER_EMAILS; other admins are added by an owner."""

from __future__ import annotations

import logging
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from app.claim_sheet import ClaimSheetError, claim_backend, claims_configured
from app.identity import normalize_email, owner_emails

logger = logging.getLogger(__name__)

ADMIN_COLUMNS = ["email", "name", "role", "active", "created_at", "created_by"]
SGT = ZoneInfo("Asia/Singapore")


def _now() -> str:
    return datetime.now(SGT).strftime("%Y-%m-%d %H:%M SGT")


def _row(item: dict[str, str]) -> dict[str, str]:
    return {key: str(item.get(key, "")).strip() for key in ADMIN_COLUMNS}


def list_admins() -> list[dict[str, str]]:
    seed_owners()
    if not claims_configured():
        return [_owner_row(email) for email in owner_emails()]
    try:
        grid = claim_backend().admins_grid()
    except Exception as exc:
        logger.warning("admin store read failed (%s)", exc.__class__.__name__)
        return [_owner_row(email) for email in owner_emails()]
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


def _owner_row(email: str) -> dict[str, str]:
    return {
        "email": email,
        "name": email.split("@", 1)[0],
        "role": "owner",
        "active": "yes",
        "created_at": _now(),
        "created_by": "system",
    }


def seed_owners() -> None:
    owners = owner_emails()
    if not owners or not claims_configured():
        return
    try:
        backend = claim_backend()
        grid = backend.admins_grid()
    except Exception as exc:
        logger.warning("admin owner seed skipped (%s)", exc.__class__.__name__)
        return
    existing = list_admins_from_grid(grid)
    known = {row["email"] for row in existing}
    changed = False
    for email in owners:
        if email not in known:
            existing.append(_owner_row(email))
            changed = True
        else:
            for row in existing:
                if row["email"] == email and row.get("role") != "owner":
                    row["role"] = "owner"
                    row["active"] = "yes"
                    changed = True
    if changed or not grid:
        write_admins(existing)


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
    grid = [ADMIN_COLUMNS] + [[row.get(key, "") for key in ADMIN_COLUMNS] for row in rows]
    claim_backend().write_admins(grid)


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


def add_admin(*, email: str, name: str, role: str, created_by: str) -> dict[str, str]:
    email = normalize_email(email)
    if not email or "@" not in email:
        raise ValueError("Enter an email address.")
    if role not in ("owner", "admin"):
        raise ValueError("Role must be owner or admin.")
    rows = list_admins()
    if any(row["email"] == email for row in rows):
        raise ValueError("That admin is already on the list.")
    record = {
        "email": email,
        "name": (name or email.split("@", 1)[0]).strip(),
        "role": role,
        "active": "yes",
        "created_at": _now(),
        "created_by": created_by,
    }
    rows.append(record)
    write_admins(rows)
    return record


def set_admin_active(email: str, active: bool) -> None:
    email = normalize_email(email)
    rows = list_admins()
    found = False
    for row in rows:
        if row["email"] == email:
            if row.get("role") == "owner" and email in owner_emails() and not active:
                raise ValueError("The seeded owner cannot be deactivated.")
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
        raise ValueError("The seeded owner cannot be removed.")
    rows = [row for row in list_admins() if row["email"] != email]
    write_admins(rows)
