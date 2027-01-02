"""Login URL swap: designer /login, admin /login/admin, old designer redirects."""

from __future__ import annotations

BROWSER = {"Accept": "text/html,application/xhtml+xml"}


def test_root_sends_visitors_to_designer_login(client):
    response = client.get("/", headers=BROWSER, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    page = client.get("/login")
    assert page.status_code == 200
    assert "Designer sign in" in page.text
    assert 'action="/login"' in page.text
    assert 'href="/login/admin"' in page.text
    assert "Admin sign in" in page.text


def test_admin_login_lives_at_login_admin(client):
    page = client.get("/login/admin")
    assert page.status_code == 200
    assert "Admin sign in" in page.text
    assert 'action="/login/admin"' in page.text
    assert 'href="/login"' in page.text
    assert "Designer sign in" in page.text
    forgot = client.get("/login/forgot")
    assert forgot.status_code == 200
    assert 'href="/login/admin"' in forgot.text
    set_password = client.get("/login/set-password")
    assert set_password.status_code == 200
    assert 'href="/login/admin"' in set_password.text


def test_admin_pages_redirect_to_admin_login(client):
    response = client.get("/admin", headers=BROWSER, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login/admin?next=/admin"
    designer = client.get("/id", headers=BROWSER, follow_redirects=False)
    assert designer.status_code == 303
    assert designer.headers["location"] == "/login?next=/id"


def test_old_designer_login_urls_redirect_and_keep_query(client):
    moved = client.get("/id/login?next=/id", headers=BROWSER, follow_redirects=False)
    assert moved.status_code == 301
    assert moved.headers["location"] == "/login?next=/id"
    code = client.get("/id/login/code?next=/claim/abc", follow_redirects=False)
    assert code.status_code == 301
    assert code.headers["location"] == "/login/code?next=/claim/abc"
    posted = client.post(
        "/id/login",
        data={"email": "robin@example.test", "phone": "31230001", "next": "/id"},
        follow_redirects=False,
    )
    assert posted.status_code == 307
    assert posted.headers["location"] == "/login"
    posted_code = client.post("/id/login/code?next=/id", data={"code": "000000"}, follow_redirects=False)
    assert posted_code.status_code == 307
    assert posted_code.headers["location"] == "/login/code?next=/id"


def test_old_designer_post_still_starts_sign_in(client, monkeypatch):
    from app.claim_mail import sent_messages, set_mail_sender
    from app.claim_sheet import MemoryClaimBackend, set_claim_backend
    from tests.test_spin import ENTRY_HEADER, ID_A, _entry, _events

    monkeypatch.setenv("CLAIM_LINK_SECRET", "claim-link-secret-for-tests")
    set_claim_backend(MemoryClaimBackend(entries=[ENTRY_HEADER, _entry()], events=_events(), claims=[]))
    set_mail_sender(lambda _message: None)
    sent = client.post("/id/login", data={"email": "robin@example.test", "phone": ID_A}, follow_redirects=True)
    assert sent.status_code == 200
    assert "code is on its way" in sent.text
    code = sent_messages()[-1]["body"].split("code is ", 1)[1].split(".", 1)[0]
    verified = client.post("/id/login/code", data={"code": code}, follow_redirects=True)
    assert verified.status_code == 200
    assert client.get("/id").status_code == 200


def test_set_password_email_link_stays_on_existing_path(client, monkeypatch):
    from app.admin_store import add_admin, set_password
    from app.claim_mail import sent_messages, set_mail_sender
    from app.claim_sheet import MemoryClaimBackend, set_claim_backend

    monkeypatch.setenv("ADMIN_OWNER_EMAILS", "owner@example.test")
    monkeypatch.setenv("CLAIM_BASE_URL", "https://history.renofiesta.sg")
    set_claim_backend(MemoryClaimBackend())
    set_mail_sender(lambda _message: None)
    set_password("owner@example.test", "test-admin-password")
    client.post("/login/admin", data={"email": "owner@example.test", "password": "test-admin-password"}, follow_redirects=False)
    add_admin(email="new-admin@example.test", name="New", created_by="owner@example.test")
    client.post("/admin/accounts/reset", data={"email": "new-admin@example.test"}, follow_redirects=False)
    body = sent_messages()[-1]["body"]
    assert "https://history.renofiesta.sg/login/set-password?token=" in body
    token = body.split("/login/set-password?token=", 1)[1].split()[0]
    page = client.get(f"/login/set-password?token={token}")
    assert page.status_code == 200
    assert "Set your password" in page.text
