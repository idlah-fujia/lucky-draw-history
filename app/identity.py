"""Normalise designer and admin identity fields."""

from __future__ import annotations

import os
import re

from app.phones import normalize_phone

_SPACE = re.compile(r"\s+")


def normalize_email(value: str) -> str:
    return _SPACE.sub("", value or "").casefold()


def normalize_designer_phone(value: str) -> str | None:
    return normalize_phone(value)


def owner_emails() -> list[str]:
    raw = os.environ.get("ADMIN_OWNER_EMAILS", "").strip()
    return [normalize_email(part) for part in raw.split(",") if normalize_email(part)]


def mask_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) >= 10 and digits.startswith("65"):
        digits = digits[-8:]
    if len(digits) < 4:
        return "****"
    return "****" + digits[-4:]
