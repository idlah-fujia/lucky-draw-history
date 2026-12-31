"""One-time import of Lucky Draw Prize Redemption Form responses.

The uploaded CSV is parsed in memory only. Dry-run never writes. Apply writes
Status rows with source=import and never overrides admin or claim statuses.
"""

from __future__ import annotations

import csv
import io
import secrets
import threading
import time
from difflib import SequenceMatcher
from typing import Any

from app.phones import normalize_phone, phone_tokens
from app.refresh import canon_firm, clean_str, map_form_event
from app.win_status import (
    SOURCE_ADMIN,
    SOURCE_IMPORT,
    STATUS_CLAIMED,
    STATUS_IN_PROGRESS_WIN,
    STATUS_LABELS,
    STATUS_SUBMITTED_WIN,
    STATUS_VOID,
    claim_status_for_win,
    current_stored,
    list_status_records,
    phone_last4,
    snapshot_from_row,
    status_label,
    upsert_status,
    _claim_indexes,
)

PREVIEW_TTL_SECONDS = 30 * 60
STATUS_RANK = {
    STATUS_CLAIMED: 4,
    STATUS_IN_PROGRESS_WIN: 3,
    STATUS_SUBMITTED_WIN: 2,
    STATUS_VOID: 1,
}

FORM_COLUMNS = (
    "Timestamp",
    "Email address",
    "Event Name/Date",
    "Interior Design Company",
    "Designer Name",
    "Designer Number",
    "Homeowner Name",
    "Homeowner Number",
    "Proof of Confirmation",
    "Declarations",
    "Delivery Address",
    "Name of Prize",
    "Value",
    "Given?",
    "Verified?",
    "Remarks",
)

_lock = threading.Lock()
_previews: dict[str, dict[str, Any]] = {}


def map_given(value: str) -> str:
    text = clean_str(value).casefold()
    if text == "yes":
        return STATUS_CLAIMED
    if text == "no":
        return STATUS_IN_PROGRESS_WIN
    if text == "":
        return STATUS_SUBMITTED_WIN
    if text == "nil":
        return STATUS_VOID
    return ""


def normalize_sg_phone(value: str) -> str:
    direct = normalize_phone(value)
    if direct:
        return direct
    tokens = phone_tokens(value)
    if len(tokens) == 1:
        return next(iter(tokens))
    digits = "".join(ch for ch in (value or "") if ch.isdigit())
    if len(digits) == 10 and digits.startswith("65"):
        digits = digits[2:]
    if len(digits) == 8:
        return digits
    return ""


def _norm_name(value: str) -> str:
    return " ".join(clean_str(value).casefold().split())


def _similar(left: str, right: str) -> float:
    a, b = _norm_name(left), _norm_name(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.9
    return SequenceMatcher(None, a, b).ratio()


def _one_digit_off(left: str, right: str) -> bool:
    if len(left) != 8 or len(right) != 8 or left == right:
        return False
    return sum(a != b for a, b in zip(left, right)) == 1


def parse_form_csv(payload: bytes | str) -> list[dict[str, str]]:
    if isinstance(payload, bytes):
        text = payload.decode("utf-8-sig")
    else:
        text = payload.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("The CSV has no header row.")
    headers = {clean_str(name): name for name in reader.fieldnames if name}
    missing = [name for name in ("Homeowner Number", "Homeowner Name", "Given?") if name not in headers]
    if missing:
        raise ValueError("The CSV is missing columns: " + ", ".join(missing))
    rows: list[dict[str, str]] = []
    for index, raw in enumerate(reader, start=2):
        item = {key: clean_str(raw.get(headers.get(key, key), "")) for key in FORM_COLUMNS}
        if not any(item.values()):
            continue
        item["_line"] = str(index)
        rows.append(item)
    return rows


def _win_phones(row: dict[str, str]) -> set[str]:
    tokens = phone_tokens(row.get("homeowner_number", ""))
    if tokens:
        return tokens
    one = normalize_sg_phone(row.get("homeowner_number", ""))
    return {one} if one else set()


def _confirm_score(form: dict[str, str], win: dict[str, str]) -> dict[str, float]:
    firm = canon_firm(form.get("Interior Design Company")) or form.get("Interior Design Company", "")
    return {
        "name": _similar(form.get("Homeowner Name", ""), win.get("homeowner", "")),
        "designer": _similar(form.get("Designer Name", ""), win.get("designer_name", "")),
        "firm": _similar(firm, win.get("id_firm", "")),
        "prize": _similar(form.get("Name of Prize", ""), win.get("item_won", "")),
    }


def _event_hint(form: dict[str, str], win: dict[str, str]) -> bool:
    code = map_form_event(form.get("Event Name/Date", ""), form.get("Timestamp", ""))
    event = clean_str(win.get("event"))
    if code and code != "PRE_UNKNOWN" and code in event:
        return True
    hint = _norm_name(form.get("Event Name/Date", ""))
    return bool(hint and hint in _norm_name(event))


def _classify_against(form: dict[str, str], wins: list[dict[str, str]]) -> dict[str, Any]:
    phone = normalize_sg_phone(form.get("Homeowner Number", ""))
    mapped = map_given(form.get("Given?", ""))
    result: dict[str, Any] = {
        "line": form.get("_line", ""),
        "homeowner_name": form.get("Homeowner Name", ""),
        "designer_name": form.get("Designer Name", ""),
        "firm": form.get("Interior Design Company", ""),
        "prize": form.get("Name of Prize", ""),
        "event_hint": form.get("Event Name/Date", ""),
        "given": form.get("Given?", ""),
        "mapped_status": mapped,
        "mapped_label": status_label(mapped) if mapped else "",
        "phone_last4": phone_last4(form.get("Homeowner Number", "")),
        "phone_masked": ("****" + phone[-4:]) if len(phone) == 8 else "****",
        "classification": "unmatched",
        "reason": "",
        "proposed_win_id": "",
        "proposed_label": "",
        "candidates": [],
    }
    if not mapped:
        result["reason"] = "Given? is not Yes, No, blank, or NIL."
        return result
    if not phone:
        result["reason"] = "Homeowner number is not an 8-digit Singapore phone."
        return result

    exact = [win for win in wins if phone in _win_phones(win)]
    if len(exact) > 1:
        ranked = sorted(exact, key=lambda win: (not _event_hint(form, win), win.get("win_id", "")))
        result["classification"] = "ambiguous"
        result["reason"] = "Homeowner phone matches more than one win."
        result["candidates"] = [_candidate(form, win) for win in ranked]
        result["proposed_win_id"] = ranked[0].get("win_id", "")
        result["proposed_label"] = _win_label(ranked[0])
        return result
    if len(exact) == 1:
        win = exact[0]
        scores = _confirm_score(form, win)
        name_ok = scores["name"] >= 0.82
        firm_ok = scores["firm"] >= 0.82 or not _norm_name(form.get("Interior Design Company", ""))
        designer_ok = scores["designer"] >= 0.82 or not _norm_name(form.get("Designer Name", ""))
        prize_ok = scores["prize"] >= 0.7 or not _norm_name(form.get("Name of Prize", ""))
        result["candidates"] = [_candidate(form, win)]
        result["proposed_win_id"] = win.get("win_id", "")
        result["proposed_label"] = _win_label(win)
        if name_ok and firm_ok and (designer_ok or prize_ok or scores["designer"] == 0.0):
            result["classification"] = "confident"
            result["reason"] = "Phone matches and the name and firm agree."
            return result
        result["classification"] = "needs_review"
        if not name_ok and not firm_ok:
            result["reason"] = "Phone matches but the homeowner name and firm differ."
        elif not name_ok:
            result["reason"] = "Phone matches but the homeowner name differs."
        else:
            result["reason"] = "Phone matches but the firm differs."
        return result

    near = []
    for win in wins:
        for stored in _win_phones(win):
            if _one_digit_off(phone, stored):
                scores = _confirm_score(form, win)
                if scores["name"] >= 0.82 and scores["designer"] >= 0.82:
                    near.append(win)
                    break
    if len(near) > 1:
        result["classification"] = "ambiguous"
        result["reason"] = "Phone is one digit off and matches more than one win with the same name and designer."
        result["candidates"] = [_candidate(form, win) for win in near]
        result["proposed_win_id"] = near[0].get("win_id", "")
        result["proposed_label"] = _win_label(near[0])
        return result
    if len(near) == 1:
        win = near[0]
        result["classification"] = "needs_review"
        result["reason"] = "Phone is off by one digit; homeowner name and designer match."
        result["candidates"] = [_candidate(form, win)]
        result["proposed_win_id"] = win.get("win_id", "")
        result["proposed_label"] = _win_label(win)
        return result

    result["reason"] = "No live win matched this homeowner phone."
    return result


def _win_label(win: dict[str, str]) -> str:
    parts = [
        win.get("event") or "",
        win.get("homeowner") or "",
        win.get("item_won") or "",
        win.get("win_id") or "",
    ]
    return " · ".join(part for part in parts if part)


def _candidate(form: dict[str, str], win: dict[str, str]) -> dict[str, str]:
    scores = _confirm_score(form, win)
    return {
        "win_id": win.get("win_id", ""),
        "label": _win_label(win),
        "event": win.get("event", ""),
        "homeowner": win.get("homeowner", ""),
        "firm": win.get("id_firm", ""),
        "prize": win.get("item_won", ""),
        "name_score": f"{scores['name']:.2f}",
    }


def preview_import(csv_bytes: bytes, wins: list[dict[str, str]]) -> dict[str, Any]:
    form_rows = parse_form_csv(csv_bytes)
    classified = [_classify_against(row, wins) for row in form_rows]
    counts = {
        "confident": 0,
        "needs_review": 0,
        "ambiguous": 0,
        "unmatched": 0,
        "total": len(classified),
    }
    for row in classified:
        counts[row["classification"]] = counts.get(row["classification"], 0) + 1
    token = secrets.token_urlsafe(16)
    payload = {
        "created": time.time(),
        "rows": classified,
        "counts": counts,
        "wins": {win.get("win_id", ""): win for win in wins if win.get("win_id")},
    }
    with _lock:
        _purge_locked()
        _previews[token] = payload
    return {"token": token, "rows": classified, "counts": counts}


def get_preview(token: str) -> dict[str, Any] | None:
    with _lock:
        _purge_locked()
        payload = _previews.get(token or "")
        if payload is None:
            return None
        return {
            "token": token,
            "rows": [dict(row) for row in payload["rows"]],
            "counts": dict(payload["counts"]),
            "wins": dict(payload["wins"]),
        }


def preview_csv(preview: dict[str, Any]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "line",
            "classification",
            "reason",
            "phone_masked",
            "homeowner_name",
            "designer_name",
            "firm",
            "prize",
            "given",
            "mapped_status",
            "proposed_win_id",
            "proposed_label",
        ]
    )
    for row in preview.get("rows") or []:
        writer.writerow(
            [
                row.get("line", ""),
                row.get("classification", ""),
                row.get("reason", ""),
                row.get("phone_masked", ""),
                row.get("homeowner_name", ""),
                row.get("designer_name", ""),
                row.get("firm", ""),
                row.get("prize", ""),
                row.get("given", ""),
                row.get("mapped_status", ""),
                row.get("proposed_win_id", ""),
                row.get("proposed_label", ""),
            ]
        )
    return buffer.getvalue()


def _best_status(statuses: list[str]) -> str:
    ranked = [status for status in statuses if status in STATUS_RANK]
    if not ranked:
        return ""
    return max(ranked, key=lambda status: STATUS_RANK[status])


def _blocked_reason(win_id: str, claims_by_id: dict[str, dict[str, str]]) -> str:
    stored = current_stored(win_id)
    if stored and clean_str(stored.get("source")).lower() == SOURCE_ADMIN:
        return "admin"
    if claim_status_for_win(win_id, claims_by_id):
        return "claim"
    return ""


def apply_import(
    token: str,
    *,
    accepted_lines: set[str],
    chosen_wins: dict[str, str],
    actor: str,
) -> dict[str, Any]:
    preview = get_preview(token)
    if preview is None:
        raise ValueError("This preview expired. Upload the CSV again.")
    wins = preview["wins"]
    chosen_rows: list[tuple[dict[str, Any], str]] = []
    for row in preview["rows"]:
        line = str(row.get("line", ""))
        classification = row.get("classification")
        win_id = ""
        if classification == "confident":
            win_id = row.get("proposed_win_id", "")
        elif classification in {"needs_review", "ambiguous"} and line in accepted_lines:
            win_id = chosen_wins.get(line) or row.get("proposed_win_id", "")
        if not win_id or win_id not in wins:
            continue
        if not row.get("mapped_status"):
            continue
        chosen_rows.append((row, win_id))

    by_win: dict[str, list[str]] = {}
    for row, win_id in chosen_rows:
        by_win.setdefault(win_id, []).append(row.get("mapped_status", ""))

    claims_by_id, _codes = _claim_indexes()
    list_status_records(force=True)
    written = 0
    skipped = 0
    unchanged = 0
    changes: list[dict[str, str]] = []
    for win_id, statuses in by_win.items():
        blocked = _blocked_reason(win_id, claims_by_id)
        if blocked:
            skipped += 1
            continue
        wanted = _best_status(statuses)
        if not wanted:
            skipped += 1
            continue
        stored = current_stored(win_id)
        if stored and stored.get("status") == wanted and stored.get("source") == SOURCE_IMPORT:
            unchanged += 1
            continue
        old = stored.get("status") if stored else "unclaimed"
        win = wins[win_id]
        upsert_status(
            win_id=win_id,
            status=wanted,
            source=SOURCE_IMPORT,
            updated_by=actor,
            note="form import",
            snapshot=snapshot_from_row(win),
        )
        written += 1
        changes.append(
            {
                "win_id": win_id,
                "old": old or "unclaimed",
                "new": wanted,
                "label": STATUS_LABELS.get(wanted, wanted),
            }
        )
    return {"written": written, "skipped": skipped, "unchanged": unchanged, "changes": changes}


def _purge_locked() -> None:
    cutoff = time.time() - PREVIEW_TTL_SECONDS
    stale = [key for key, value in _previews.items() if float(value.get("created") or 0) < cutoff]
    for key in stale:
        _previews.pop(key, None)


def reset_import_previews() -> None:
    with _lock:
        _previews.clear()
