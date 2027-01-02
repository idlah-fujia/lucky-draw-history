"""Designer and admin email sign-in. Fixture identities only."""

from __future__ import annotations

from app.admin_store import add_admin
from app.claim_mail import sent_messages, set_mail_sender
from app.claim_sheet import MemoryClaimBackend, set_claim_backend
from app.claim_token import issue_claim_token
from app.otp import CODE_SENT
from tests.test_spin import ENTRY_HEADER, HO_A, ID_A, ID_B, _entry, _events

SECRET = "claim-link-secret-for-tests"
BROWSER = {"Accept": "text/html,application/xhtml+xml"}


def _sheet(*rows):
    backend = MemoryClaimBackend(entries=[ENTRY_HEADER, *rows], events=_events(), claims=[])
    set_claim_backend(backend)
    return backend


def _code_from_mail() -> str:
    body = sent_messages()[-1]["body"]
    return body.split("code is ", 1)[1].split(".", 1)[0]


def test_designer_login_is_enumeration_safe(client, monkeypatch):
    monkeypatch.setenv("CLAIM_LINK_SECRET", SECRET)
    _sheet(_entry())
    set_mail_sender(lambda _message: None)
    matched = client.post("/id/login", data={"email": "robin@example.test", "phone": ID_A})
    missed = client.post("/id/login", data={"email": "other@example.test", "phone": ID_B})
    assert matched.status_code == 200
    assert missed.status_code == 200
    assert CODE_SENT in matched.text
    assert CODE_SENT in missed.text
    assert "Pat Lee" not in matched.text
    assert "Pat Lee" not in missed.text
    bodies = [item["body"] for item in sent_messages()]
    assert any("code is " in body for body in bodies)
    assert sum("code is " in body for body in bodies) == 1


def test_designer_code_expires_and_locks(client, monkeypatch):
    monkeypatch.setenv("CLAIM_LINK_SECRET", SECRET)
    _sheet(_entry())
    set_mail_sender(lambda _message: None)
    client.post("/id/login", data={"email": "robin@example.test", "phone": ID_A})
    code = _code_from_mail()
    monkeypatch.setattr("app.otp.time.time", lambda: 2_000_000_000)
    expired = client.post("/id/login/code", data={"code": code}, follow_redirects=False)
    assert expired.status_code == 401
    assert "ldh_id" not in expired.cookies

    monkeypatch.undo()
    monkeypatch.setenv("CLAIM_LINK_SECRET", SECRET)
    client.post("/id/login", data={"email": "robin@example.test", "phone": ID_A})
    for _ in range(5):
        bad = client.post("/id/login/code", data={"code": "000000"}, follow_redirects=False)
        assert bad.status_code == 401
    locked = client.post("/id/login/code", data={"code": _code_from_mail()}, follow_redirects=False)
    assert locked.status_code == 401
    assert "Too many attempts" in locked.text


def test_claim_url_without_session_redirects_to_id_login(client, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAIM_LINK_SECRET", SECRET)
    monkeypatch.setenv("CLAIM_UPLOAD_DIR", str(tmp_path / "proofs"))
    _sheet(_entry())
    token = issue_claim_token("ABCD2345", SECRET)
    response = client.get(f"/claim/{token}", headers=BROWSER, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/id/login")
    assert "Pat Lee" not in response.text


def test_wrong_designer_cannot_open_another_claim(client, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAIM_LINK_SECRET", SECRET)
    monkeypatch.setenv("CLAIM_UPLOAD_DIR", str(tmp_path / "proofs"))
    other = _entry(
        id="e2",
        code="WXYZ6789",
        designer_name="Kai Moss",
        designer_phone=ID_B,
        designer_email="kai@example.test",
        homeowner_name="Jo Tan",
        homeowner_phone=HO_A,
    )
    _sheet(_entry(), other)
    set_mail_sender(lambda _message: None)
    client.post("/id/login", data={"email": "kai@example.test", "phone": ID_B})
    client.post("/id/login/code", data={"code": _code_from_mail()}, follow_redirects=False)
    token = issue_claim_token("ABCD2345", SECRET)
    blocked = client.get(f"/claim/{token}", headers=BROWSER, follow_redirects=False)
    assert blocked.status_code == 404
    assert "Pat Lee" not in blocked.text
    dash = client.get("/id")
    assert "Jo Tan" in dash.text
    assert "Pat Lee" not in dash.text
    history = client.get("/", headers=BROWSER, follow_redirects=False)
    assert history.status_code == 303
    assert history.headers["location"] == "/id"


def test_admin_accounts_are_open_to_any_admin(client, monkeypatch):
    monkeypatch.setenv("ADMIN_OWNER_EMAILS", "fujia@idlah.sg")
    monkeypatch.delenv("ADMIN_PASSWORD_LOGIN", raising=False)
    _sheet(_entry())
    set_mail_sender(lambda _message: None)
    add_admin(email="eden@idlah.sg", name="Eden", role="admin", created_by="fujia@idlah.sg")
    from app.admin_store import set_password

    set_password("eden@idlah.sg", "eden-admin-pass")
    set_password("fujia@idlah.sg", "owner-admin-pass")

    client.post("/login", data={"email": "eden@idlah.sg", "password": "eden-admin-pass"}, follow_redirects=False)
    assert client.get("/admin").status_code == 200
    page = client.get("/admin/accounts")
    assert page.status_code == 200
    assert "eden@idlah.sg" in page.text
    added = client.post(
        "/admin/accounts",
        data={"email": "ops@example.test", "name": "Ops"},
        follow_redirects=False,
    )
    assert added.status_code == 303
    listing = client.get("/admin/accounts")
    assert "ops@example.test" in listing.text
    redirected = client.get("/admin/admins", follow_redirects=False)
    assert redirected.status_code == 303
    assert redirected.headers["location"] == "/admin/accounts"
