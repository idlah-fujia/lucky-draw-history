"""Win notes: designer and admin fields, escaping, and permissions. Fake data only."""

from __future__ import annotations

from app.activity import list_activity
from app.claim_sheet import MemoryClaimBackend, set_claim_backend
from app.store import store
from app.win_status import (
    STATUS_CLAIMED,
    STATUS_COLUMNS,
    STATUS_UNCLAIMED,
    align_status_grid,
    attach_notes,
    current_stored,
    resolve_status,
    upsert_status,
    upsert_win_note,
)
from tests.conftest import OWNER_EMAIL, ROWS, ensure_test_admin
from tests.test_spin import ENTRY_HEADER, HO_A, ID_A, ID_B, _entry, _events

BROWSER = {"Accept": "text/html,application/xhtml+xml"}
PASSWORD = "test-admin-password"
ADMIN_SECRET = "INTERNAL-ADMIN-NOTE-NEVER-SHOW"
DESIGNER_NOTE = "Please call before delivery.\nUse the side gate."
XSS_NOTE = '<script>alert("xss")</script>\nSecond line & more'


def sign_in_admin(client):
    ensure_test_admin()
    response = client.post("/login/admin", data={"email": OWNER_EMAIL, "password": PASSWORD}, follow_redirects=False)
    assert response.status_code == 303
    return response


def _backend():
    backend = MemoryClaimBackend(
        entries=[
            ENTRY_HEADER,
            _entry(),
            _entry(
                id="e9",
                designer_phone=ID_B,
                designer_email="kai@example.test",
                designer_name="Kai Moss",
                homeowner_name="Sam Ong",
                homeowner_phone="31230004",
            ),
        ],
        events=_events(),
        claims=[],
    )
    set_claim_backend(backend)
    return backend


def _designer_rows():
    return [
        {**ROWS[0], "id_number": ID_A, "designer_name": "Robin Ash"},
        {
            **ROWS[1],
            "id_number": ID_B,
            "designer_name": "Kai Moss",
            "win_id": "pre:other",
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
    ]


def _sign_in_designer(client, email="robin@example.test", phone=ID_A):
    from app.claim_mail import sent_messages, set_mail_sender

    set_mail_sender(lambda _message: None)
    client.post("/login", data={"email": email, "phone": phone})
    code = sent_messages()[-1]["body"].split("code is ", 1)[1].split(".", 1)[0]
    response = client.post("/login/code", data={"code": code}, follow_redirects=False)
    assert response.status_code == 303
    return response


def test_align_status_grid_adds_note_columns_at_end_without_losing_data():
    old_header = [
        "win_id",
        "status",
        "source",
        "updated_at",
        "updated_by",
        "note",
        "event",
        "firm",
        "homeowner",
        "prize",
        "homeowner_phone_last4",
    ]
    grid = [
        old_header,
        ["pre:p1", "claimed", "admin", "2026-11-25T16:47:00+08:00", "owner@example.test", "form import", "RF1", "North Studio", "Pat Lee", "Oak voucher", "4444"],
    ]
    aligned = align_status_grid(grid)
    assert aligned[0] == STATUS_COLUMNS
    assert aligned[0][:11] == old_header
    assert aligned[1][:11] == grid[1]
    assert aligned[1][11:] == ["", "", "", "", "", ""]


def test_legacy_status_rows_without_note_columns_still_resolve(client):
    backend = _backend()
    backend.status = [
        [
            "win_id",
            "status",
            "source",
            "updated_at",
            "updated_by",
            "event",
            "firm",
            "homeowner",
            "prize",
            "homeowner_phone_last4",
        ],
        ["pre:p1", "claimed", "admin", "2026-11-25T16:47:00+08:00", "owner@example.test", "RF1", "North Studio", "Pat Lee", "Oak voucher", "4444"],
    ]
    from app.win_status import invalidate_status_cache

    invalidate_status_cache()
    assert resolve_status("pre:p1") == STATUS_CLAIMED
    stored = current_stored("pre:p1")
    assert stored is not None
    assert stored["status"] == STATUS_CLAIMED
    assert stored["designer_note"] == ""
    assert stored["admin_note"] == ""
    sign_in_admin(client)
    page = client.get("/admin")
    assert page.status_code == 200
    assert "Pat Lee" in page.text
    assert 'data-status="claimed"' in page.text


def test_admin_can_save_both_notes_without_changing_status(client):
    _backend()
    upsert_status(win_id="pre:p1", status=STATUS_CLAIMED, source="admin", updated_by=OWNER_EMAIL, snapshot=ROWS[0])
    sign_in_admin(client)
    designer_saved = client.post(
        "/admin/note",
        data={"win_id": "pre:p1", "kind": "designer_note", "note": DESIGNER_NOTE},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert designer_saved.status_code == 200
    payload = designer_saved.json()
    assert payload["ok"] is True
    assert payload["note"] == DESIGNER_NOTE
    admin_saved = client.post(
        "/admin/note",
        data={"win_id": "pre:p1", "kind": "admin_note", "note": ADMIN_SECRET},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert admin_saved.status_code == 200
    stored = current_stored("pre:p1")
    assert stored is not None
    assert stored["status"] == STATUS_CLAIMED
    assert stored["source"] == "admin"
    assert stored["designer_note"] == DESIGNER_NOTE
    assert stored["admin_note"] == ADMIN_SECRET
    assert stored["designer_note_updated_by"] == OWNER_EMAIL
    assert stored["admin_note_updated_by"] == OWNER_EMAIL
    assert stored["designer_note_updated_at"]
    assert stored["admin_note_updated_at"]
    assert resolve_status("pre:p1") == STATUS_CLAIMED
    listing = client.get("/admin")
    assert "Note for designer" in listing.text
    assert "Admin note" in listing.text
    assert "Internal, admins only" in listing.text
    assert "Please call before delivery." in listing.text
    assert ADMIN_SECRET in listing.text
    assert "Last updated by" in listing.text
    assert "SGT" in listing.text
    actions = [row["action"] for row in list_activity()]
    assert actions.count("win_note") >= 2
    details = [row["detail"] for row in list_activity() if row["action"] == "win_note"]
    assert any("designer note saved" in detail for detail in details)
    assert any("admin note saved" in detail for detail in details)


def test_status_save_keeps_existing_notes(client):
    _backend()
    upsert_win_note(win_id="pre:p1", kind="designer_note", note=DESIGNER_NOTE, updated_by=OWNER_EMAIL, snapshot=ROWS[0])
    upsert_win_note(win_id="pre:p1", kind="admin_note", note=ADMIN_SECRET, updated_by=OWNER_EMAIL, snapshot=ROWS[0])
    sign_in_admin(client)
    saved = client.post(
        "/admin/status",
        data={"win_id": "pre:p1", "status": "void"},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert saved.status_code == 200
    stored = current_stored("pre:p1")
    assert stored is not None
    assert stored["status"] == "void"
    assert stored["designer_note"] == DESIGNER_NOTE
    assert stored["admin_note"] == ADMIN_SECRET


def test_notes_are_escaped_in_admin_html(client):
    _backend()
    sign_in_admin(client)
    saved = client.post(
        "/admin/note",
        data={"win_id": "pre:p1", "kind": "designer_note", "note": XSS_NOTE},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert saved.status_code == 200
    page = client.get("/admin")
    assert "<script>alert" not in page.text
    assert "&lt;script&gt;" in page.text
    assert "Second line" in page.text
    assert "&amp; more" in page.text


def test_non_admin_cannot_write_notes(client, monkeypatch):
    _backend()
    unsigned = client.post(
        "/admin/note",
        data={"win_id": "pre:p1", "kind": "admin_note", "note": ADMIN_SECRET},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert unsigned.status_code in {303, 401, 403}

    monkeypatch.setenv("VIEWER_PASSWORD", "viewer-password")
    client.post("/login/admin", data={"password": "viewer-password"}, follow_redirects=False)
    denied = client.post(
        "/admin/note",
        data={"win_id": "pre:p1", "kind": "designer_note", "note": DESIGNER_NOTE},
        headers=BROWSER,
        follow_redirects=False,
    )
    assert denied.status_code == 403

    store.set_rows(_designer_rows())
    client.post("/logout")
    _sign_in_designer(client)
    designer_admin = client.post(
        "/admin/note",
        data={"win_id": "pre:p1", "kind": "admin_note", "note": ADMIN_SECRET},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert designer_admin.status_code in {303, 401, 403}
    stored = current_stored("pre:p1")
    assert stored is None or stored.get("admin_note") != ADMIN_SECRET


def test_designer_sees_own_note_and_never_admin_note(client):
    _backend()
    store.set_rows(_designer_rows())
    upsert_win_note(win_id="pre:p1", kind="designer_note", note=DESIGNER_NOTE, updated_by=OWNER_EMAIL, snapshot=ROWS[0])
    upsert_win_note(win_id="pre:p1", kind="admin_note", note=ADMIN_SECRET, updated_by=OWNER_EMAIL, snapshot=ROWS[0])
    upsert_win_note(
        win_id="pre:other",
        kind="designer_note",
        note="Kai private designer note",
        updated_by="kai@example.test",
        snapshot=_designer_rows()[1],
    )
    upsert_win_note(
        win_id="pre:other",
        kind="admin_note",
        note="Kai internal admin note",
        updated_by=OWNER_EMAIL,
        snapshot=_designer_rows()[1],
    )
    _sign_in_designer(client)
    dash = client.get("/id")
    assert dash.status_code == 200
    assert "Designer note" in dash.text
    assert "Please call before delivery." in dash.text
    assert "Use the side gate." in dash.text
    assert ADMIN_SECRET not in dash.text
    assert "Kai private designer note" not in dash.text
    assert "Kai internal admin note" not in dash.text
    assert "admin_note" not in dash.text
    assert "Internal, admins only" not in dash.text
    attached = attach_notes(_designer_rows(), include_admin=False)
    for row in attached:
        assert "admin_note" not in row
        assert ADMIN_SECRET not in "".join(row.values())


def test_designer_can_save_own_note_and_cannot_write_others(client):
    _backend()
    store.set_rows(_designer_rows())
    upsert_status(win_id="pre:p1", status=STATUS_CLAIMED, source="admin", updated_by=OWNER_EMAIL, snapshot=ROWS[0])
    _sign_in_designer(client)
    saved = client.post(
        "/id/note",
        data={"win_id": "pre:p1", "kind": "designer_note", "note": DESIGNER_NOTE},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert saved.status_code == 200
    payload = saved.json()
    assert payload["ok"] is True
    assert payload["note"] == DESIGNER_NOTE
    assert "admin_note" not in payload
    assert ADMIN_SECRET not in saved.text
    stored = current_stored("pre:p1")
    assert stored is not None
    assert stored["designer_note"] == DESIGNER_NOTE
    assert stored["status"] == STATUS_CLAIMED
    assert stored["designer_note_updated_by"] == "robin@example.test"
    blocked = client.post(
        "/id/note",
        data={"win_id": "pre:other", "kind": "designer_note", "note": "should not save"},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert blocked.status_code == 403
    other = current_stored("pre:other")
    assert other is None or other.get("designer_note") != "should not save"
    admin_kind = client.post(
        "/id/note",
        data={"win_id": "pre:p1", "kind": "admin_note", "note": ADMIN_SECRET},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert admin_kind.status_code == 403
    stored = current_stored("pre:p1")
    assert stored is not None
    assert stored.get("admin_note") != ADMIN_SECRET
    dash = client.get("/id")
    assert DESIGNER_NOTE.split("\n", 1)[0] in dash.text
    assert "Last updated by you" in dash.text
    actions = [row for row in list_activity() if row["action"] == "win_note"]
    assert any(row["actor_type"] == "designer" and row["result"] == "ok" for row in actions)
    assert any(row["result"] == "blocked" for row in actions)


def test_designer_note_write_is_rate_limited(client):
    _backend()
    store.set_rows(_designer_rows())
    _sign_in_designer(client)
    last = None
    for index in range(11):
        last = client.post(
            "/id/note",
            data={"win_id": "pre:p1", "kind": "designer_note", "note": f"note {index}"},
            headers={"Accept": "application/json"},
            follow_redirects=False,
        )
    assert last is not None
    assert last.status_code == 429


def test_note_length_limit(client):
    _backend()
    sign_in_admin(client)
    too_long = "x" * 501
    refused = client.post(
        "/admin/note",
        data={"win_id": "pre:p1", "kind": "admin_note", "note": too_long},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert refused.status_code == 400
    stored = current_stored("pre:p1")
    assert stored is None or stored.get("admin_note") != too_long
    assert resolve_status("pre:p1") == STATUS_UNCLAIMED
