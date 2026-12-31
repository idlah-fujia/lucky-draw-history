"""Winner fields this app stores, plus the Status column shown after Value."""

from __future__ import annotations

FIELDS: tuple[tuple[str, str], ...] = (
    ("event", "Event"),
    ("id_firm", "ID Firm"),
    ("designer_name", "Designer Name"),
    ("id_number", "ID Number"),
    ("homeowner", "Homeowner"),
    ("homeowner_number", "Homeowner Number"),
    ("item_won", "Item Won"),
    ("prize_value", "Value"),
)

FIELD_KEYS: tuple[str, ...] = tuple(key for key, _label in FIELDS)

DISPLAY_FIELDS: tuple[tuple[str, str], ...] = FIELDS + (("status", "Status"),)

STORED_KEYS: tuple[str, ...] = FIELD_KEYS + ("win_id",)


def empty_row() -> dict[str, str]:
    return {key: "" for key in FIELD_KEYS}
