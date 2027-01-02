"""Designer dashboard claims for every win source. Fake data only."""

from __future__ import annotations

from app.claim_mail import set_mail_sender
from app.claim_sheet import MemoryClaimBackend, set_claim_backend
from app.claim_token import issue_claim_token, verify_claim_token
from app.store import store
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, ensure_test_admin
from tests.test_spin import ENTRY_HEADER, HO_A, ID_A, ID_B, _entry, _events

SECRET = "claim-link-secret-for-tests"
BROWSER = {"Accept": "text/html,application/xhtml+xml"}

DESIGNER_ROWS = [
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
        "id_firm": "North Studio",
        "designer_name": "Robin Ash",
        "id_number": ID_A,
        "homeowner": "Jo Tan",
        "homeowner_number": "31230002",
        "item_won": "60 grab",
        "prize_value": "$60",
        "win_id": "rc:RF2:12[0]",
    },
    {
        "event": "Reno Fiesta November 2026",
        "id_firm": "supreme houzz",
        "designer_name": "Robin Ash",
        "id_number": ID_A,
        "homeowner": "Alex Ng",
        "homeowner_number": "31230003",
        "item_won": "$40 Grab voucher",
        "prize_value": "$40",
        "win_id": "spin:e1",
    },
    {
        "event": "RF2 (2 Feb 2026)",
        "id_firm": "South Studio",
        "designer_name": "Kai Moss",
        "id_number": ID_B,
        "homeowner": "Sam Ong",
        "homeowner_number": "31230004",
        "item_won": "Lamp",
        "prize_value": "",
        "win_id": "pre:other",
    },
]


def _ready(monkeypatch):
    monkeypatch.setenv("CLAIM_LINK_SECRET", SECRET)
    set_claim_backend(
        MemoryClaimBackend(
            entries=[ENTRY_HEADER, _entry()],
            events=_events(),
            claims=[],
        )
    )
    ensure_test_admin()
    store.set_rows(DESIGNER_ROWS)
    set_mail_sender(lambda _message: None)


def _sign_in(client):
    client.post("/login", data={"email": "robin@example.test", "phone": ID_A})
    from app.claim_mail import sent_messages

    code = sent_messages()[-1]["body"].split("code is ", 1)[1].split(".", 1)[0]
    verified = client.post("/login/code", data={"code": code}, follow_redirects=False)
    assert verified.status_code == 303


def test_id_requires_verified_session(client, monkeypatch):
    _ready(monkeypatch)
    blocked = client.get("/id", headers=BROWSER, follow_redirects=False)
    assert blocked.status_code == 303
    assert blocked.headers["location"].startswith("/login")
    api = client.get("/id", headers={"Accept": "application/json"}, follow_redirects=False)
    assert api.status_code == 401
    claim = client.get("/claim/" + issue_claim_token("pre:p1", SECRET), headers=BROWSER, follow_redirects=False)
    assert claim.status_code == 303
    assert claim.headers["location"].startswith("/login")


def test_login_form_posts_to_id_login(client):
    page = client.get("/login")
    assert page.status_code == 200
    assert 'method="post"' in page.text
    assert 'action="/login"' in page.text
    assert 'type="submit"' in page.text
    assert "Send code" in page.text
    login = client.get("/login/admin")
    assert 'href="/login"' in login.text
    assert 'href="/login/admin"' in page.text
    assert "Break-glass" not in login.text


def test_dashboard_lists_all_sources_with_claim_buttons(client, monkeypatch):
    _ready(monkeypatch)
    _sign_in(client)
    dash = client.get("/id")
    assert dash.status_code == 200
    assert "Pat Lee" in dash.text
    assert "Jo Tan" in dash.text
    assert "Alex Ng" in dash.text
    assert "Sam Ong" not in dash.text
    assert dash.text.count("Click here to claim") == 3
    assert 'data-label="Claim"' not in dash.text
    assert "claim-status-link" in dash.text
    assert "status-row-unclaimed" in dash.text
    for win_id in ("pre:p1", "rc:RF2:12[0]"):
        token = issue_claim_token(win_id, SECRET)
        assert f"/claim/{token}" in dash.text
        opened = client.get(f"/claim/{token}")
        assert opened.status_code == 200
        assert "Claim this prize" in opened.text
        started = client.post(f"/claim/{token}/start", follow_redirects=False)
        assert started.status_code == 303
        details = client.get(f"/claim/{token}/details")
        assert details.status_code == 200
        assert "Prize delivery address" in details.text
        assert 'type="submit"' in details.text
    spin_token = issue_claim_token("ABCD2345", SECRET)
    assert f"/claim/{spin_token}" in dash.text
    spin_page = client.get(f"/claim/{spin_token}")
    assert spin_page.status_code == 200


def test_win_id_claim_token_round_trip():
    token = issue_claim_token("pre:p1", SECRET)
    assert verify_claim_token(token, SECRET) == "pre:p1"
    assert verify_claim_token(token, "other-secret") is None


def test_whole_row_status_classes_are_rendered(client, monkeypatch):
    _ready(monkeypatch)
    from app.win_status import upsert_status

    upsert_status(win_id="pre:p1", status="claimed", source="admin", updated_by=OWNER_EMAIL)
    upsert_status(win_id="rc:RF2:12[0]", status="submitted", source="admin", updated_by=OWNER_EMAIL)
    ensure_test_admin()
    client.post("/login/admin", data={"email": OWNER_EMAIL, "password": OWNER_PASSWORD}, follow_redirects=False)
    admin = client.get("/admin")
    assert "status-row-claimed" in admin.text
    assert "status-row-submitted" in admin.text
    assert "status-row-unclaimed" in admin.text
    css = client.get("/static/style.css").text
    assert "safe-area-inset-bottom" in css
    assert "--nav-bottom-clearance" in css
    assert ":has(" not in css
    assert "status-row-claimed" in css
    assert "status-row-submitted" in css
    assert "status-row-in_progress" in css
    assert "status-row-void" in css
    _sign_in(client)
    dash = client.get("/id")
    assert "status-row-claimed" in dash.text
    assert "Click here to claim" in dash.text
