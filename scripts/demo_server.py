"""Local demo server with fake winner, claim, account, and activity data."""

from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo

os.environ.setdefault("ADMIN_OWNER_EMAILS", "owner@example.test")
os.environ.setdefault("DEMO_ADMIN_PASSWORD", "demo-admin-password")
os.environ.setdefault("SESSION_SECRET", "demo-session-secret-value")
os.environ.setdefault("SKIP_STARTUP_REFRESH", "1")
os.environ.setdefault("CLAIM_LINK_SECRET", "claim-link-secret-for-demo")
os.environ.setdefault("CLAIM_BASE_URL", "http://127.0.0.1:43123")
os.environ.setdefault("CLAIM_UPLOAD_DIR", "/tmp/lucky-draw-demo-proofs")

from app.activity import log_activity
from app.admin_store import seed_owners, set_password
from app.claim_sheet import CLAIM_COLUMNS, MemoryClaimBackend, set_claim_backend
from app.claim_token import issue_claim_token
from app.main import app
from app.store import store
from app.win_status import upsert_status, upsert_win_note
from tests.test_spin import ENTRY_HEADER, EVENT_HEADER, HO_A, ID_A, _entry, _events

ROWS = [
    {
        "event": "RF1 (1 Jan 2026)",
        "id_firm": "North Studio",
        "designer_name": "Robin Ash",
        "id_number": ID_A,
        "homeowner": "Pat Lee",
        "homeowner_number": HO_A,
        "item_won": "Oak voucher",
        "prize_value": "",
        "win_id": "pre:p1",
    },
    {
        "event": "RF2 (2 Feb 2026)",
        "id_firm": "South Studio",
        "designer_name": "Kai Moss",
        "id_number": "62340002",
        "homeowner": "Jo Tan",
        "homeowner_number": "31230002",
        "item_won": "60 grab",
        "prize_value": "$60",
        "win_id": "pre:p2",
    },
    {
        "event": "Reno Fiesta November 2026",
        "id_firm": "supreme houzz",
        "designer_name": "Robin Ash",
        "id_number": ID_A,
        "homeowner": "Pat Lee",
        "homeowner_number": HO_A,
        "item_won": "$40 Grab voucher",
        "prize_value": "$40",
        "win_id": "spin:e1",
    },
    {
        "event": "Hall Night",
        "id_firm": "North Studio",
        "designer_name": "Robin Ash",
        "id_number": ID_A,
        "homeowner": "Alex Ng",
        "homeowner_number": "31230003",
        "item_won": "IKEA100",
        "prize_value": "$100",
        "win_id": "spin:e2",
    },
    {
        "event": "RF3 (3 Mar 2026)",
        "id_firm": "North Studio",
        "designer_name": "Robin Ash",
        "id_number": ID_A,
        "homeowner": "Mei Koh",
        "homeowner_number": "31230005",
        "item_won": "Dining voucher",
        "prize_value": "",
        "win_id": "rc:RF3:44[0]",
    },
    {
        "event": "Hall Night",
        "id_firm": "North Studio",
        "designer_name": "Robin Ash",
        "id_number": ID_A,
        "homeowner": "Chris Loh",
        "homeowner_number": "31230006",
        "item_won": "Tool kit",
        "prize_value": "",
        "win_id": "spin:e3",
    },
]


def seed() -> str:
    store.set_rows(ROWS, updated_at=datetime(2026, 11, 25, 16, 47, tzinfo=ZoneInfo("Asia/Singapore")))
    backend = MemoryClaimBackend(
        entries=[
            ENTRY_HEADER,
            _entry(),
            _entry(id="e2", code="EFGH6789", homeowner_name="Alex Ng", homeowner_phone="31230003", prize_label="IKEA100"),
            _entry(id="e3", code="IJKL2345", homeowner_name="Chris Loh", homeowner_phone="31230006", prize_label="Tool kit"),
        ],
        events=_events(),
        claims=[
            CLAIM_COLUMNS,
            [
                "CLM-1001",
                "ABCD2345",
                "Reno Fiesta November 2026",
                "Robin Ash",
                ID_A,
                "supreme houzz",
                "Pat Lee",
                "$40 Grab voucher",
                "12 Example Street",
                "",
                "2026-11-22T10:00:00+08:00",
                "2026-11-22T10:00:00+08:00",
                "1",
                "submitted",
                "2026-11-22T10:00:00+08:00",
                "",
                "",
                "",
                "",
                "2026-11-22T10:00:00+08:00",
            ],
        ],
    )
    set_claim_backend(backend)
    seed_owners()
    set_password("owner@example.test", os.environ.get("DEMO_ADMIN_PASSWORD", "demo-admin-password"))
    upsert_status(win_id="pre:p1", status="claimed", source="admin", updated_by="owner@example.test")
    upsert_status(win_id="spin:e1", status="submitted", source="admin", updated_by="owner@example.test")
    upsert_status(win_id="pre:p2", status="void", source="admin", updated_by="owner@example.test")
    upsert_status(win_id="spin:e2", status="in_progress", source="admin", updated_by="owner@example.test")
    upsert_win_note(
        win_id="pre:p1",
        kind="designer_note",
        note="Please bring the signed delivery form\nto the collection desk.",
        updated_by="owner@example.test",
    )
    upsert_win_note(
        win_id="pre:p1",
        kind="admin_note",
        note="Internal: hold prize until Friday.",
        updated_by="owner@example.test",
    )
    upsert_win_note(
        win_id="spin:e1",
        kind="designer_note",
        note="Homeowner asked for a Saturday slot.",
        updated_by="robin@example.test",
    )
    log_activity(actor_type="admin", actor_email="owner@example.test", action="admin_login", result="ok", detail="demo")
    log_activity(actor_type="designer", actor_email="robin@example.test", action="claim_submit", target="CLM-1001", result="ok")
    log_activity(actor_type="system", action="refresh", result="ok", detail="demo seed")
    return issue_claim_token("ABCD2345")


CLAIM_TOKEN = seed()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "43123")), log_level="warning")
