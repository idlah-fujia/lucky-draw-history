"""Editable claim declaration and terms. Change claim_terms.json, including tnc_version."""

from __future__ import annotations

import json
from pathlib import Path

TERMS_PATH = Path(__file__).resolve().parent / "claim_terms.json"


def load_terms() -> dict:
    payload = json.loads(TERMS_PATH.read_text(encoding="utf-8"))
    version = str(payload.get("tnc_version") or "").strip()
    declaration = str(payload.get("declaration") or "").strip()
    terms = [str(item).strip() for item in payload.get("terms") or [] if str(item).strip()]
    if not version or not declaration or not terms:
        raise RuntimeError("claim terms file is incomplete")
    return {
        "tnc_version": version,
        "declaration": declaration,
        "terms": terms,
        "approval_note": str(payload.get("approval_note") or "").strip(),
    }
