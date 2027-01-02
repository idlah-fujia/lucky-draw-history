"""Designer prize-claim rules: gating, drafts, status, and submission."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.claim_mail import notify_admins, notify_designer
from app.claim_token import (
    claim_base_url,
    claim_secret,
    claims_available,
    is_win_id,
    normalize_claim_key,
    normalize_spin_code,
)
from app.claim_sheet import (
    ClaimSheetError,
    claim_by_code,
    claim_by_id,
    claims_configured,
    event_meta_for,
    find_entry_by_code,
    find_entry_by_id,
    list_claims,
    save_claim,
)
from app.claim_storage import proof_store
from app.claim_terms import load_terms
from app.claim_upload import UploadError, validate_uploads
from app.refresh import canon_firm, clean_str
from app.spin import is_fake_test_number, is_test_event, spin_event_label, _completed_spin

logger = logging.getLogger(__name__)

SGT = ZoneInfo("Asia/Singapore")
DRAFT_COOKIE = "ldh_claim"
DRAFT_MAX_AGE = 2 * 60 * 60

STATUS_SUBMITTED = "submitted"
STATUS_IN_PROGRESS = "in_progress"
STATUS_DELIVERED = "delivered"
STATUS_REOPENED = "reopened"

STATUS_LABELS = {
    STATUS_SUBMITTED: "Submitted",
    STATUS_IN_PROGRESS: "In progress",
    STATUS_DELIVERED: "Delivered",
    STATUS_REOPENED: "Reopened",
}

# Temporary production trial: only these Entries rows may bypass the test-event
# and 8000xxxx claim block. Match by entry id or spin code.
CLAIM_TEST_ALLOWED_ENTRY_IDS = frozenset({"TEST-designer-view-1", "TEST-designer-view-2"})
CLAIM_TEST_ALLOWED_SPIN_CODES = frozenset({"TESTDV01", "TESTDV02"})


class ClaimError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.status_code = status_code
        super().__init__(message)


def now_sgt() -> datetime:
    return datetime.now(SGT)


def stamp(moment: datetime | None = None) -> str:
    value = moment or now_sgt()
    if value.tzinfo is None:
        value = value.replace(tzinfo=SGT)
    return value.astimezone(SGT).strftime("%Y-%m-%d %H:%M SGT")


def parse_stamp(value: str) -> datetime | None:
    text = clean_str(value).replace(" SGT", "")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(text[:19] if "T" in text else text, fmt)
            return parsed.replace(tzinfo=SGT)
        except ValueError:
            continue
    return None


def format_display(value: str) -> str:
    parsed = parse_stamp(value)
    if parsed is None:
        return value or "—"
    return parsed.strftime("%-d %b %Y, %H:%M SGT") if hasattr(parsed, "strftime") else value


def _draft_key() -> bytes:
    secret = claim_secret() or "claim-draft-unavailable"
    return hashlib.sha256(("claim-draft:" + secret).encode("utf-8")).digest()


def issue_draft(payload: dict[str, Any]) -> str:
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    packed = base64.urlsafe_b64encode(body).rstrip(b"=").decode("ascii")
    digest = hmac.new(_draft_key(), packed.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{packed}.{digest}"


def read_draft(token: str | None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    packed, digest = token.rsplit(".", 1)
    expected = hmac.new(_draft_key(), packed.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(digest, expected):
        return None
    padded = packed + "=" * (-len(packed) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    try:
        if int(payload.get("exp") or 0) < int(datetime.now(timezone.utc).timestamp()):
            return None
    except (TypeError, ValueError):
        return None
    return payload


def new_draft(spin_code: str) -> dict[str, Any]:
    return {
        "code": normalize_claim_key(spin_code),
        "started": True,
        "address": "",
        "proofs": [],
        "exp": int(datetime.now(timezone.utc).timestamp()) + DRAFT_MAX_AGE,
    }


def _allowlisted_entry_id(value: str) -> bool:
    wanted = clean_str(value).casefold()
    return bool(wanted) and wanted in {item.casefold() for item in CLAIM_TEST_ALLOWED_ENTRY_IDS}


def is_allowlisted_test_entry(entry: dict[str, str] | None) -> bool:
    if not entry:
        return False
    code = normalize_spin_code(entry.get("code", ""))
    return _allowlisted_entry_id(entry.get("id", "")) or code in CLAIM_TEST_ALLOWED_SPIN_CODES


def is_allowlisted_test_claim_key(value: str) -> bool:
    raw = "".join((value or "").split())
    key = normalize_claim_key(value)
    if not raw and not key:
        return False
    if key in CLAIM_TEST_ALLOWED_SPIN_CODES or _allowlisted_entry_id(raw):
        return True
    if raw.casefold().startswith("spin:"):
        return _allowlisted_entry_id(raw.split(":", 1)[1])
    return False


def claim_is_test(claim: dict[str, str] | None) -> bool:
    if not claim:
        return False
    return is_allowlisted_test_claim_key(claim.get("spin_code", ""))


def public_win(entry: dict[str, str]) -> dict[str, str]:
    meta = event_meta_for(entry)
    event, _code = spin_event_label(entry, meta)
    return {
        "event": event,
        "homeowner_name": clean_str(entry.get("homeowner_name")),
        "designer_name": clean_str(entry.get("designer_name")),
        "id_company": canon_firm(entry.get("id_company")) or clean_str(entry.get("id_company")),
        "prize_label": clean_str(entry.get("prize_label") or entry.get("prize_id")),
        "designer_email": clean_str(entry.get("designer_email")),
        "spin_code": normalize_spin_code(entry.get("code", "")),
    }


def entry_is_claimable(entry: dict[str, str] | None) -> bool:
    if not entry:
        return False
    meta = {}
    try:
        meta = event_meta_for(entry)
    except Exception:
        meta = {}
    allowlisted = is_allowlisted_test_entry(entry)
    if not allowlisted and is_test_event(
        entry.get("event_name"),
        entry.get("event_slug"),
        entry.get("event_edition"),
        meta.get("name"),
        meta.get("edition"),
        meta.get("slug"),
    ):
        return False
    if not allowlisted and (
        is_fake_test_number(entry.get("homeowner_phone")) or is_fake_test_number(entry.get("designer_phone"))
    ):
        return False
    return _completed_spin(entry)


def history_row(win_id: str) -> dict[str, str] | None:
    from app.store import store

    wanted = normalize_claim_key(win_id)
    rows, _updated, _err, _loaded = store.snapshot()
    for row in rows:
        if normalize_claim_key(row.get("win_id", "")) == wanted:
            return row
    return None


def public_history_win(row: dict[str, str], *, claim_key: str) -> dict[str, str]:
    return {
        "event": clean_str(row.get("event")),
        "homeowner_name": clean_str(row.get("homeowner") or row.get("homeowner_name")),
        "designer_name": clean_str(row.get("designer_name")),
        "id_company": clean_str(row.get("id_firm")),
        "prize_label": clean_str(row.get("item_won") or row.get("prize")),
        "designer_email": "",
        "spin_code": normalize_claim_key(claim_key),
        "win_id": clean_str(row.get("win_id")),
        "designer_phone": clean_str(row.get("id_number")),
    }


def resolve_claim_key(payload: str) -> str:
    """Map a token payload to the Claims-tab key used for this win."""
    key = normalize_claim_key(payload)
    if not is_win_id(key):
        return normalize_spin_code(key)
    if key.startswith("spin:"):
        entry = find_entry_by_id(key.split(":", 1)[1])
        code = normalize_spin_code((entry or {}).get("code", ""))
        if code:
            return code
    return key


def _history_claimable(row: dict[str, str] | None) -> bool:
    if not row:
        return False
    from app.phones import phone_tokens
    from app.spin import is_fake_test_number

    if is_allowlisted_test_claim_key(row.get("win_id", "")):
        return True
    if any(is_fake_test_number(phone) for phone in phone_tokens(row.get("id_number", ""))):
        return False
    if any(is_fake_test_number(phone) for phone in phone_tokens(row.get("homeowner_number", ""))):
        return False
    return True


def load_claimable(spin_code: str) -> tuple[dict[str, str], dict[str, str] | None]:
    if not claims_available():
        raise ClaimError("Prize claims are not available yet.", 503)
    if not claims_configured():
        raise ClaimError("Prize claims are not available yet.", 503)
    claim_key = resolve_claim_key(spin_code)
    try:
        existing = claim_by_code(claim_key)
        entry = None if is_win_id(claim_key) else find_entry_by_code(claim_key)
        row = history_row(claim_key) if is_win_id(claim_key) else None
        if row is None and entry is not None:
            row = history_row(f"spin:{entry.get('id') or ''}")
    except ClaimSheetError as exc:
        raise ClaimError("Prize claims are not available yet.", 503) from exc
    except Exception as exc:
        logger.warning("claim lookup failed (%s)", exc.__class__.__name__)
        raise ClaimError("Prize claims are unavailable right now. Try again shortly.", 503) from exc
    if existing and existing.get("status") != STATUS_REOPENED:
        if entry is not None:
            return public_win(entry), existing
        if row is not None:
            return public_history_win(row, claim_key=claim_key), existing
        return public_win({"code": claim_key, **existing}), existing
    if entry is not None:
        if not entry_is_claimable(entry):
            raise ClaimError("This claim link is not valid for a prize claim.", 404)
        win = public_win(entry)
        win["win_id"] = f"spin:{entry.get('id') or ''}"
        win["designer_phone"] = clean_str(entry.get("designer_phone"))
        return win, existing
    if row is not None and _history_claimable(row):
        from app.win_status import STATUS_VOID, resolve_status

        if resolve_status(row.get("win_id", "")) == STATUS_VOID:
            raise ClaimError("This claim link is not valid for a prize claim.", 404)
        return public_history_win(row, claim_key=claim_key), existing
    raise ClaimError("This claim link is not valid for a prize claim.", 404)


def effective_status(claim: dict[str, str], *, persist: bool = True) -> dict[str, str]:
    status = clean_str(claim.get("status")).lower() or STATUS_SUBMITTED
    if status == STATUS_DELIVERED:
        claim = dict(claim)
        claim["status"] = STATUS_DELIVERED
        return claim
    if status == STATUS_REOPENED:
        return claim
    submitted = parse_stamp(claim.get("submitted_at", ""))
    due = False
    if submitted is not None:
        due = now_sgt().date() > submitted.date()
    if status == STATUS_SUBMITTED and (due or claim.get("in_progress_at")):
        claim = dict(claim)
        claim["status"] = STATUS_IN_PROGRESS
        if not claim.get("in_progress_at"):
            claim["in_progress_at"] = stamp()
            claim["in_progress_by"] = "system"
            claim["updated_at"] = claim["in_progress_at"]
            if persist:
                try:
                    save_claim(claim)
                    from app.activity import log_activity

                    log_activity(
                        actor_type="system",
                        action="claim_in_progress",
                        target=claim.get("claim_id") or claim.get("spin_code") or "",
                        result="ok",
                        detail="auto",
                    )
                except Exception as exc:
                    logger.warning("claim auto progress write failed (%s)", exc.__class__.__name__)
        return claim
    claim = dict(claim)
    claim["status"] = status
    return claim


def status_view(claim: dict[str, str]) -> dict[str, str]:
    current = effective_status(claim)
    return {
        **current,
        "status_label": STATUS_LABELS.get(current.get("status", ""), current.get("status", "")),
        "submitted_display": format_display(current.get("submitted_at", "")),
        "in_progress_display": format_display(current.get("in_progress_at", "")),
        "delivered_display": format_display(current.get("delivered_at", "")),
        "is_test": "yes" if claim_is_test(current) else "",
    }


def clean_address(value: str) -> str:
    text = clean_str(value)
    if len(text) < 8:
        raise ClaimError("Enter the prize delivery address.")
    if len(text) > 400:
        raise ClaimError("The delivery address is too long.")
    return text


def store_proofs(files: list[tuple[str, bytes]]) -> list[dict[str, str]]:
    try:
        accepted = validate_uploads(files)
    except UploadError as exc:
        raise ClaimError(str(exc)) from exc
    store = proof_store()
    saved: list[dict[str, str]] = []
    for item in accepted:
        key = str(item["key"])
        store.save(key, item["data"], str(item["mime"]))  # type: ignore[arg-type]
        saved.append({"key": key, "mime": str(item["mime"])})
    return saved


def submit_claim(
    *,
    spin_code: str,
    draft: dict[str, Any],
    declaration: bool,
    terms: bool,
    status_url: str = "",
) -> dict[str, str]:
    if not declaration or not terms:
        raise ClaimError("Tick the declaration and the terms before submitting.")
    claim_key = resolve_claim_key(spin_code)
    win, existing = load_claimable(claim_key)
    if existing and existing.get("status") != STATUS_REOPENED:
        raise ClaimError("This prize has already been claimed.", 409)
    entry = None if is_win_id(claim_key) else find_entry_by_code(claim_key)
    row = history_row(claim_key) if is_win_id(claim_key) else None
    if entry is None and row is None and not win:
        raise ClaimError("This claim link is not valid for a prize claim.", 404)
    address = clean_address(str(draft.get("address") or ""))
    proofs = draft.get("proofs") or []
    if not proofs:
        raise ClaimError("Upload at least one photo or PDF of the deposit or contract.")
    terms_doc = load_terms()
    now = stamp()
    record = {
        "claim_id": (existing or {}).get("claim_id") or ("clm_" + secrets.token_hex(6)),
        "spin_code": normalize_claim_key(claim_key),
        "event": win["event"],
        "designer_name": win["designer_name"],
        "designer_phone": "",
        "id_company": win["id_company"],
        "homeowner_name": win["homeowner_name"],
        "prize_label": win["prize_label"],
        "delivery_address": address,
        "proof_keys": ",".join(item.get("key", "") for item in proofs if item.get("key")),
        "declaration_ack_at": now,
        "tnc_ack_at": now,
        "tnc_version": terms_doc["tnc_version"],
        "status": STATUS_SUBMITTED,
        "submitted_at": now,
        "in_progress_at": "",
        "in_progress_by": "",
        "delivered_at": "",
        "delivered_by": "",
        "updated_at": now,
    }
    try:
        if entry is not None:
            record["designer_phone"] = clean_str(entry.get("designer_phone"))
        else:
            record["designer_phone"] = clean_str((row or {}).get("id_number") or win.get("designer_phone", ""))
        save_claim(record)
    except Exception as exc:
        logger.warning("claim write failed (%s)", exc.__class__.__name__)
        raise ClaimError("The claim could not be saved. Try again shortly.", 503) from exc
    admin_url = f"{claim_base_url()}/admin/claims/{record['claim_id']}"
    notify_admins(
        claim_id=record["claim_id"],
        event=record["event"],
        prize=record["prize_label"],
        designer_name=record["designer_name"],
        id_company=record["id_company"],
        homeowner_name=record["homeowner_name"],
        admin_url=admin_url,
        test=claim_is_test(record) or is_allowlisted_test_entry(entry),
    )
    notify_designer(
        to=win.get("designer_email", ""),
        prize=record["prize_label"],
        status_url=status_url or f"{claim_base_url()}/claim",
    )
    return record


def admin_claims(*, query: str = "", status: str = "", event: str = "") -> list[dict[str, str]]:
    rows = []
    for item in list_claims():
        current = status_view(item)
        if status and current.get("status") != status:
            continue
        if event and current.get("event") != event:
            continue
        blob = " ".join(current.get(key, "") for key in current).casefold()
        if query and query.casefold() not in blob:
            continue
        rows.append(current)
    rows.sort(key=lambda row: row.get("submitted_at", ""), reverse=True)
    return rows


def set_claim_status(claim_id: str, status: str, *, role: str) -> dict[str, str]:
    if role != "admin":
        raise ClaimError("Administrators only.", 403)
    claim = claim_by_id(claim_id)
    if claim is None:
        raise ClaimError("That claim was not found.", 404)
    current = effective_status(claim)
    wanted = clean_str(status).lower()
    now = stamp()
    if wanted == STATUS_IN_PROGRESS:
        if current.get("status") == STATUS_DELIVERED:
            raise ClaimError("A delivered claim cannot move back to In progress.")
        current["status"] = STATUS_IN_PROGRESS
        current["in_progress_at"] = current.get("in_progress_at") or now
        current["in_progress_by"] = role
        current["updated_at"] = now
    elif wanted == STATUS_DELIVERED:
        current["status"] = STATUS_DELIVERED
        current["delivered_at"] = now
        current["delivered_by"] = role
        if not current.get("in_progress_at"):
            current["in_progress_at"] = now
            current["in_progress_by"] = role
        current["updated_at"] = now
    elif wanted == STATUS_REOPENED:
        current["status"] = STATUS_REOPENED
        current["updated_at"] = now
    else:
        raise ClaimError("Choose In progress, Delivered, or Reopen.")
    save_claim(current)
    return current


def proof_keys(claim: dict[str, str]) -> list[str]:
    return [part.strip() for part in (claim.get("proof_keys") or "").split(",") if part.strip()]
