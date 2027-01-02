"""Win status labels, import matching, and admin-only edits. Fake data only."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.activity import list_activity
from app.claim_sheet import MemoryClaimBackend, set_claim_backend
from app.claims import stamp
from app.status_import import (
    apply_import,
    map_given,
    normalize_sg_phone,
    preview_import,
)
from app.store import store
from app.win_status import (
    STATUS_CLAIMED,
    STATUS_IN_PROGRESS_WIN,
    STATUS_SUBMITTED_WIN,
    STATUS_UNCLAIMED,
    STATUS_VOID,
    attach_status,
    resolve_status,
    upsert_status,
)
from tests.conftest import OWNER_EMAIL, ROWS, ensure_test_admin
from tests.test_spin import ENTRY_HEADER, HO_A, ID_A, _entry, _events

SGT = ZoneInfo("Asia/Singapore")
BROWSER = {"Accept": "text/html,application/xhtml+xml"}
PASSWORD = "test-admin-password"

FORM_HEADER = (
    "Timestamp,Email address,Event Name/Date,Interior Design Company,Designer Name,"
    "Designer Number,Homeowner Name,Homeowner Number,Proof of Confirmation,Declarations,"
    "Delivery Address,Name of Prize,Value,Given?,Verified?,Remarks"
)


def sign_in(client):
    ensure_test_admin()
    response = client.post("/login/admin", data={"email": OWNER_EMAIL, "password": PASSWORD}, follow_redirects=False)
    assert response.status_code == 303
    return response


def _backend(**kwargs):
    backend = MemoryClaimBackend(
        entries=kwargs.get("entries") or [ENTRY_HEADER, _entry()],
        events=kwargs.get("events") or _events(),
        claims=kwargs.get("claims") or [],
    )
    set_claim_backend(backend)
    return backend


def _form_row(**overrides) -> str:
    values = {
        "Timestamp": "2026-11-21 10:00:00",
        "Email address": "desk@example.test",
        "Event Name/Date": "RF1",
        "Interior Design Company": "North Studio",
        "Designer Name": "Robin Ash",
        "Designer Number": "11112222",
        "Homeowner Name": "Pat Lee",
        "Homeowner Number": "33334444",
        "Proof of Confirmation": "",
        "Declarations": "",
        "Delivery Address": "",
        "Name of Prize": "Oak voucher",
        "Value": "",
        "Given?": "Yes",
        "Verified?": "",
        "Remarks": "",
    }
    values.update(overrides)
    return ",".join(values[name] for name in FORM_HEADER.split(","))


def _csv(*rows: str) -> bytes:
    return ("\n".join([FORM_HEADER, *rows]) + "\n").encode("utf-8")


def test_given_mapping():
    assert map_given("Yes") == STATUS_CLAIMED
    assert map_given(" yes ") == STATUS_CLAIMED
    assert map_given("No") == STATUS_IN_PROGRESS_WIN
    assert map_given("") == STATUS_SUBMITTED_WIN
    assert map_given("NIL") == STATUS_VOID
    assert map_given(" nil ") == STATUS_VOID


def test_phone_normalisation():
    assert normalize_sg_phone("+65 3333 4444") == "33334444"
    assert normalize_sg_phone("3333-4444") == "33334444"
    assert normalize_sg_phone("65 33334444") == "33334444"
    assert normalize_sg_phone("33334444") == "33334444"
    assert normalize_sg_phone("1234") == ""


def test_claim_mapping_and_precedence():
    yesterday = stamp(datetime.now(SGT) - timedelta(days=1))
    claims = [
        [
            "claim_id",
            "spin_code",
            "event",
            "designer_name",
            "designer_phone",
            "id_company",
            "homeowner_name",
            "prize_label",
            "delivery_address",
            "proof_keys",
            "declaration_ack_at",
            "tnc_ack_at",
            "tnc_version",
            "status",
            "submitted_at",
            "in_progress_at",
            "in_progress_by",
            "delivered_at",
            "delivered_by",
            "updated_at",
        ],
        [
            "clm_1",
            "ABCD2345",
            "RF32",
            "Robin Ash",
            ID_A,
            "Supreme Houzz",
            "Pat Lee",
            "Lamp",
            "1 Test Street",
            "proof",
            yesterday,
            yesterday,
            "1",
            "submitted",
            yesterday,
            "",
            "",
            "",
            "",
            yesterday,
        ],
    ]
    backend = _backend(claims=claims)
    win = {
        "event": "RF32 (14–15 Nov 2026)",
        "id_firm": "Supreme Houzz",
        "designer_name": "Robin Ash",
        "id_number": ID_A,
        "homeowner": "Pat Lee",
        "homeowner_number": HO_A,
        "item_won": "Lamp",
        "prize_value": "",
        "win_id": "spin:e1",
    }
    attached = attach_status([win])[0]
    assert attached["status"] == STATUS_IN_PROGRESS_WIN
    assert attached["status_label"] == "In progress"

    backend.claims[1][13] = "delivered"
    from app.claim_sheet import invalidate_claim_cache
    from app.win_status import invalidate_status_cache

    invalidate_claim_cache("claims")
    invalidate_status_cache()
    assert resolve_status("spin:e1") == STATUS_CLAIMED

    backend.claims[1][13] = "reopened"
    invalidate_claim_cache("claims")
    invalidate_status_cache()
    assert resolve_status("spin:e1") == STATUS_UNCLAIMED

    backend.claims[1][13] = "submitted"
    backend.claims[1][14] = stamp()
    invalidate_claim_cache("claims")
    invalidate_status_cache()
    assert resolve_status("spin:e1") == STATUS_SUBMITTED_WIN

    upsert_status(
        win_id="spin:e1",
        status=STATUS_VOID,
        source="import",
        updated_by="import",
        snapshot={"event": "RF32", "firm": "Supreme Houzz", "homeowner": "Pat Lee", "prize": "Lamp", "homeowner_number": HO_A},
    )
    assert resolve_status("spin:e1") == STATUS_SUBMITTED_WIN

    upsert_status(
        win_id="spin:e1",
        status=STATUS_VOID,
        source="admin",
        updated_by="break-glass",
        snapshot={"event": "RF32", "firm": "Supreme Houzz", "homeowner": "Pat Lee", "prize": "Lamp", "homeowner_number": HO_A},
    )
    assert resolve_status("spin:e1") == STATUS_VOID


def test_import_status_used_when_no_admin_or_claim():
    _backend()
    upsert_status(
        win_id="pre:p1",
        status=STATUS_CLAIMED,
        source="import",
        updated_by="import",
        snapshot=ROWS[0],
    )
    assert resolve_status("pre:p1") == STATUS_CLAIMED
    upsert_status(
        win_id="pre:p1",
        status=STATUS_VOID,
        source="admin",
        updated_by="break-glass",
        snapshot=ROWS[0],
    )
    assert resolve_status("pre:p1") == STATUS_VOID


def test_duplicate_form_rows_keep_best_status():
    _backend()
    wins = [dict(row) for row in ROWS]
    preview = preview_import(
        _csv(
            _form_row(**{"Given?": "No"}),
            _form_row(**{"Given?": "Yes"}),
            _form_row(**{"Given?": ""}),
        ),
        wins,
    )
    assert preview["counts"]["confident"] == 3
    result = apply_import(preview["token"], accepted_lines=set(), chosen_wins={}, actor="break-glass")
    assert result["written"] == 1
    assert resolve_status("pre:p1") == STATUS_CLAIMED


def test_needs_review_and_ambiguous_classification():
    wins = [
        dict(ROWS[0]),
        {
            **ROWS[0],
            "homeowner": "Other Home",
            "item_won": "Lamp",
            "win_id": "pre:p9",
        },
        dict(ROWS[1]),
    ]
    preview = preview_import(
        _csv(
            _form_row(**{"Homeowner Name": "Different Person", "Interior Design Company": "Elsewhere"}),
            _form_row(
                **{
                    "Homeowner Name": "Jo Tan",
                    "Homeowner Number": "77778889",
                    "Designer Name": "Kai Moss",
                    "Interior Design Company": "South Studio",
                    "Name of Prize": "60 grab",
                    "Given?": "No",
                }
            ),
        ),
        wins,
    )
    classes = {row["classification"] for row in preview["rows"]}
    assert "needs_review" in classes
    reasons = " ".join(row["reason"] for row in preview["rows"])
    assert "name" in reasons.casefold() or "firm" in reasons.casefold()
    assert "one digit" in reasons

    ambiguous = preview_import(_csv(_form_row()), [dict(ROWS[0]), {**ROWS[0], "win_id": "pre:dup", "item_won": "Chair"}])
    assert ambiguous["rows"][0]["classification"] == "ambiguous"
    assert len(ambiguous["rows"][0]["candidates"]) == 2


def test_dry_run_writes_nothing_and_apply_is_idempotent(client):
    backend = _backend()
    sign_in(client)
    csv_bytes = _csv(_form_row())
    preview = client.post(
        "/admin/status-import",
        data={},
        files={"csv_file": ("responses.csv", csv_bytes, "text/csv")},
        follow_redirects=False,
    )
    assert preview.status_code == 200
    assert "Confident 1" in preview.text
    assert "****4444" in preview.text
    assert "33334444" not in preview.text
    assert backend.status == []
    token = preview.text.split('name="token" value="', 1)[1].split('"', 1)[0]
    download = client.get(f"/admin/status-import/preview.csv?token={token}")
    assert download.status_code == 200
    assert "****4444" in download.text
    assert "33334444" not in download.text

    applied = client.post("/admin/status-import/apply", data={"token": token}, follow_redirects=False)
    assert applied.status_code == 200
    assert "Wrote 1 status row" in applied.text
    assert len(backend.status) == 2
    again = client.post(
        "/admin/status-import",
        files={"csv_file": ("responses.csv", csv_bytes, "text/csv")},
    )
    token2 = again.text.split('name="token" value="', 1)[1].split('"', 1)[0]
    second = client.post("/admin/status-import/apply", data={"token": token2})
    assert "Unchanged 1" in second.text
    assert len(backend.status) == 2


def test_import_does_not_override_admin_or_claim():
    yesterday = stamp()
    claims = [
        [
            "claim_id",
            "spin_code",
            "event",
            "designer_name",
            "designer_phone",
            "id_company",
            "homeowner_name",
            "prize_label",
            "delivery_address",
            "proof_keys",
            "declaration_ack_at",
            "tnc_ack_at",
            "tnc_version",
            "status",
            "submitted_at",
            "in_progress_at",
            "in_progress_by",
            "delivered_at",
            "delivered_by",
            "updated_at",
        ],
        [
            "clm_1",
            "ABCD2345",
            "RF32",
            "Robin Ash",
            ID_A,
            "Supreme Houzz",
            "Casey Ng",
            "Lamp",
            "1 Test Street",
            "proof",
            yesterday,
            yesterday,
            "1",
            "submitted",
            yesterday,
            "",
            "",
            "",
            "",
            yesterday,
        ],
    ]
    _backend(claims=claims)
    upsert_status(win_id="pre:p1", status=STATUS_VOID, source="admin", updated_by="break-glass", snapshot=ROWS[0])
    wins = [
        dict(ROWS[0]),
        {
            "event": "RF32 (14–15 Nov 2026)",
            "id_firm": "Supreme Houzz",
            "designer_name": "Robin Ash",
            "id_number": ID_A,
            "homeowner": "Casey Ng",
            "homeowner_number": HO_A,
            "item_won": "Lamp",
            "prize_value": "",
            "win_id": "spin:e1",
        },
    ]
    preview = preview_import(
        _csv(
            _form_row(),
            _form_row(
                **{
                    "Homeowner Name": "Casey Ng",
                    "Homeowner Number": HO_A,
                    "Interior Design Company": "Supreme Houzz",
                    "Name of Prize": "Lamp",
                    "Given?": "Yes",
                }
            ),
        ),
        wins,
    )
    result = apply_import(preview["token"], accepted_lines=set(), chosen_wins={}, actor="break-glass")
    assert result["skipped"] == 2
    assert resolve_status("pre:p1") == STATUS_VOID
    assert resolve_status("spin:e1") == STATUS_SUBMITTED_WIN


def test_admin_only_edit_and_import(client):
    _backend()
    unsigned = client.get("/admin/status-import", headers=BROWSER, follow_redirects=False)
    assert unsigned.status_code == 303
    blocked = client.post("/admin/status", data={"win_id": "pre:p1", "status": "claimed"}, follow_redirects=False)
    assert blocked.status_code in {303, 401, 403}

    sign_in(client)
    page = client.get("/admin")
    assert page.status_code == 200
    assert "status-select" in page.text
    assert 'name="status"' in page.text
    assert 'data-status="unclaimed"' in page.text
    assert "Save</button>" in page.text
    assert "Unclaimed" in page.text
    assert "Claimed" in page.text
    missing_csrf = client.raw_post(
        "/admin/status",
        data={"win_id": "pre:p1", "status": "claimed"},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert missing_csrf.status_code == 403
    saved = client.post(
        "/admin/status",
        data={"win_id": "pre:p1", "status": "claimed"},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert saved.status_code == 200
    payload = saved.json()
    assert payload["ok"] is True
    assert payload["status"] == "claimed"
    assert payload["status_label"] == "Claimed"
    listing = client.get("/admin")
    assert "status-claimed" in listing.text
    assert 'data-status="claimed"' in listing.text
    actions = [row["action"] for row in list_activity()]
    assert "win_status" in actions
    detail = next(row["detail"] for row in list_activity() if row["action"] == "win_status")
    assert "Unclaimed -> Claimed" in detail
    assert "pre:p1" in next(row["target"] for row in list_activity() if row["action"] == "win_status")


def test_viewer_and_designer_cannot_change_status(client, monkeypatch):
    _backend()
    monkeypatch.setenv("VIEWER_PASSWORD", "viewer-password")
    client.post("/login/admin", data={"password": "viewer-password"}, follow_redirects=False)
    denied = client.post("/admin/status", data={"win_id": "pre:p1", "status": "void"}, headers=BROWSER, follow_redirects=False)
    assert denied.status_code == 403
    import_denied = client.get("/admin/status-import", headers=BROWSER, follow_redirects=False)
    assert import_denied.status_code == 403

    from app.claim_mail import set_mail_sender
    from app.id_session import issue_id_session, ID_COOKIE

    client.post("/logout")
    set_mail_sender(lambda _message: None)
    client.cookies.set(ID_COOKIE, issue_id_session("robin@example.test", ID_A))
    designer = client.post("/admin/status", data={"win_id": "pre:p1", "status": "void"}, headers=BROWSER, follow_redirects=False)
    assert designer.status_code in {303, 401, 403}
    dash_block = client.get("/admin/status-import", headers=BROWSER, follow_redirects=False)
    assert dash_block.status_code in {303, 401, 403}


def test_badges_on_staff_results_and_designer_dashboard(client, monkeypatch):
    monkeypatch.setenv("CLAIM_LINK_SECRET", "claim-link-secret-for-tests")
    _backend()
    store.set_rows(
        [
            {
                **ROWS[0],
                "win_id": "spin:e1",
                "homeowner_number": HO_A,
                "id_number": ID_A,
            }
        ]
    )
    sign_in(client)
    client.post("/lookup", data={"phone": ID_A}, follow_redirects=True)
    results = client.get("/results")
    assert "Status" in results.text
    assert "status-badge" in results.text
    assert "status-pill" in results.text
    assert "status-select" not in results.text
    assert "Click here to claim" in results.text

    from app.claim_mail import set_mail_sender

    set_mail_sender(lambda _message: None)
    client.post("/logout")
    client.post("/login", data={"email": "robin@example.test", "phone": ID_A})
    from app.claim_mail import sent_messages

    code = sent_messages()[-1]["body"].split("code is ", 1)[1].split(".", 1)[0]
    client.post("/login/code", data={"code": code}, follow_redirects=False)
    dash = client.get("/id")
    assert dash.status_code == 200
    assert "status-badge" in dash.text
    assert "status-pill" in dash.text
    assert "status-select" not in dash.text
    assert "Click here to claim" in dash.text
    assert "Not claimed" not in dash.text
    posted = client.post("/admin/status", data={"win_id": "spin:e1", "status": "claimed"}, follow_redirects=False)
    assert posted.status_code in {303, 401, 403}


def test_status_css_colours_match_template_classes(client):
    css = client.get("/static/style.css")
    assert css.status_code == 200
    text = css.text
    for value in ("unclaimed", "claimed", "submitted", "in_progress", "void"):
        assert f".status-{value}" in text
        assert f".status-pill.status-badge.status-{value}" in text
        assert f"select.status-select.status-{value}" in text
    assert "background-color: #d7eadc" in text
    assert "background-color: #f4d6d6" in text
    assert "background-color: #f6e7a8" in text
    assert "background-color: #e4e1dc" in text


def test_admin_status_filter(client):
    _backend()
    upsert_status(win_id="pre:p2", status=STATUS_CLAIMED, source="admin", updated_by="break-glass", snapshot=ROWS[1])
    sign_in(client)
    page = client.get("/admin?status=claimed")
    assert "Jo Tan" in page.text
    assert "Pat Lee" not in page.text
    assert "status-legend" in page.text


def test_status_filter_works_with_pagination(client):
    _backend()
    rows = []
    for index in range(105):
        rows.append(
            {
                "event": "RF1 (1 Jan 2026)",
                "id_firm": "North Studio",
                "designer_name": "Robin Ash",
                "id_number": "11112222",
                "homeowner": f"Pat {index:03d}",
                "homeowner_number": "33334444",
                "item_won": "Oak voucher",
                "prize_value": "",
                "win_id": f"pre:p{index:03d}",
            }
        )
    store.set_rows(rows)
    for index in range(105):
        status = STATUS_CLAIMED if index >= 100 else STATUS_VOID
        upsert_status(
            win_id=f"pre:p{index:03d}",
            status=status,
            source="admin",
            updated_by="break-glass",
            snapshot=rows[index],
        )
    sign_in(client)
    claimed = client.get("/admin?status=claimed")
    assert claimed.status_code == 200
    assert "Pat 100" in claimed.text
    assert "Pat 104" in claimed.text
    assert "Pat 000" not in claimed.text
    assert "Page 1 of 1" in claimed.text
    voided = client.get("/admin?status=void")
    assert "Pat 000" in voided.text
    assert "Pat 099" in voided.text
    assert "Pat 100" not in voided.text
    assert "Page 1 of 1" in voided.text
    assert 'href="/admin?status=void&amp;page=2"' not in voided.text
    store.set_rows(ROWS)
