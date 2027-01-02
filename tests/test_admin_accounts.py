"""Admin password accounts, reset links, lockout, and activity logging."""

from __future__ import annotations

from app.activity import list_activity
from app.admin_store import add_admin, find_admin, set_password
from app.claim_mail import sent_messages, set_mail_sender
from app.claim_sheet import MemoryClaimBackend, set_claim_backend
from app.passwords import password_problem
from app.reset_token import RESET_TTL
from tests.test_spin import ENTRY_HEADER, ID_A, _entry, _events

OWNER = "fujia@idlah.sg"
OWNER_PASSWORD = "owner-password-1"
ADMIN = "eden@idlah.sg"
ADMIN_PASSWORD = "admin-password-1"
BROWSER = {"Accept": "text/html,application/xhtml+xml"}


def _sheet():
    backend = MemoryClaimBackend(entries=[ENTRY_HEADER, _entry()], events=_events(), claims=[])
    set_claim_backend(backend)
    return backend


def _ready(monkeypatch):
    monkeypatch.setenv("ADMIN_OWNER_EMAILS", OWNER)
    monkeypatch.delenv("ADMIN_PASSWORD_LOGIN", raising=False)
    monkeypatch.setenv("CLAIM_BASE_URL", "https://history.renofiesta.sg")
    _sheet()
    set_mail_sender(lambda _message: None)
    set_password(OWNER, OWNER_PASSWORD)


def _token_from_mail() -> str:
    body = sent_messages()[-1]["body"]
    marker = "/login/set-password?token="
    return body.split(marker, 1)[1].split()[0]


def test_password_login_success_and_failure(client, monkeypatch):
    _ready(monkeypatch)
    bad = client.post("/login/admin", data={"email": OWNER, "password": "wrong-password"}, follow_redirects=False)
    assert bad.status_code == 401
    assert "That email or password is not correct." in bad.text
    assert "ldh_admin" not in bad.cookies
    good = client.post("/login/admin", data={"email": OWNER, "password": OWNER_PASSWORD}, follow_redirects=False)
    assert good.status_code == 303
    assert client.get("/admin").status_code == 200


def test_lockout_after_five_failures(client, monkeypatch):
    _ready(monkeypatch)
    from app.ratelimit import login_limiter, otp_email_limiter

    for _ in range(5):
        failed = client.post("/login/admin", data={"email": OWNER, "password": "wrong-password"}, follow_redirects=False)
        assert failed.status_code == 401
        login_limiter.reset()
        otp_email_limiter.reset()
    locked = client.post("/login/admin", data={"email": OWNER, "password": OWNER_PASSWORD}, follow_redirects=False)
    assert locked.status_code == 401
    assert "ldh_admin" not in locked.cookies
    actions = [row["action"] for row in list_activity()]
    assert "admin_lockout" in actions


def test_set_password_link_is_single_use_and_expires(client, monkeypatch):
    _ready(monkeypatch)
    add_admin(email=ADMIN, name="Eden", created_by=OWNER)
    client.post("/login/admin", data={"email": OWNER, "password": OWNER_PASSWORD}, follow_redirects=False)
    sent = client.post("/admin/accounts/reset", data={"email": ADMIN}, follow_redirects=False)
    assert sent.status_code == 303
    token = _token_from_mail()
    page = client.get(f"/login/set-password?token={token}")
    assert page.status_code == 200
    assert "Set your password" in page.text
    saved = client.post(
        "/login/set-password",
        data={"token": token, "password": "fresh-password-1", "confirm": "fresh-password-1"},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    reused = client.post(
        "/login/set-password",
        data={"token": token, "password": "another-password", "confirm": "another-password"},
        follow_redirects=False,
    )
    assert reused.status_code == 400

    client.post("/logout", follow_redirects=False)
    client.post("/login/admin", data={"email": OWNER, "password": OWNER_PASSWORD}, follow_redirects=False)
    client.post("/admin/accounts/reset", data={"email": ADMIN}, follow_redirects=False)
    expired_token = _token_from_mail()
    monkeypatch.setattr("app.reset_token.time.time", lambda: 2_000_000_000)
    expired = client.get(f"/login/set-password?token={expired_token}")
    assert "expired" in expired.text
    assert RESET_TTL == 24 * 60 * 60


def test_forgot_password_does_not_enumerate(client, monkeypatch):
    _ready(monkeypatch)
    missing = client.post("/login/forgot", data={"email": "nobody@example.test"})
    known = client.post("/login/forgot", data={"email": OWNER})
    assert missing.status_code == 200
    assert known.status_code == 200
    notice = "If that account exists, a set-password link is on its way."
    assert notice in missing.text
    assert notice in known.text
    bodies = [item["body"] for item in sent_messages()]
    assert sum("Set your IDLah admin password" in item["subject"] for item in sent_messages()) == 1
    assert any("Check Spam" in body or "check Spam" in body for body in bodies)


def test_account_create_disable_and_disabled_cannot_login(client, monkeypatch):
    _ready(monkeypatch)
    client.post("/login/admin", data={"email": OWNER, "password": OWNER_PASSWORD}, follow_redirects=False)
    created = client.post("/admin/accounts", data={"email": ADMIN, "name": "Eden"}, follow_redirects=False)
    assert created.status_code == 303
    token = _token_from_mail()
    client.post("/logout", follow_redirects=False)
    client.post(
        "/login/set-password",
        data={"token": token, "password": ADMIN_PASSWORD, "confirm": ADMIN_PASSWORD},
        follow_redirects=False,
    )
    assert client.get("/admin").status_code == 200
    client.post("/logout", follow_redirects=False)
    client.post("/login/admin", data={"email": OWNER, "password": OWNER_PASSWORD}, follow_redirects=False)
    disabled = client.post("/admin/accounts/disable", data={"email": ADMIN}, follow_redirects=False)
    assert disabled.status_code == 303
    client.post("/logout", follow_redirects=False)
    blocked = client.post("/login/admin", data={"email": ADMIN, "password": ADMIN_PASSWORD}, follow_redirects=False)
    assert blocked.status_code == 401
    owner_block = client.post("/login/admin", data={"email": OWNER, "password": OWNER_PASSWORD}, follow_redirects=False)
    assert owner_block.status_code == 303
    cannot = client.post("/admin/accounts/disable", data={"email": OWNER}, follow_redirects=False)
    assert cannot.status_code == 400
    assert "cannot be disabled" in cannot.text


def test_password_change_invalidates_other_sessions(client, monkeypatch):
    _ready(monkeypatch)
    first = client.post("/login/admin", data={"email": OWNER, "password": OWNER_PASSWORD}, follow_redirects=False)
    cookie = first.cookies.get("ldh_admin")
    changed = client.post(
        "/admin/account/password",
        data={"current": OWNER_PASSWORD, "password": "newer-password-1", "confirm": "newer-password-1"},
        follow_redirects=False,
    )
    assert changed.status_code == 303
    client.cookies.clear()
    client.cookies.set("ldh_admin", cookie)
    stale = client.get("/admin", headers={"Accept": "application/json"}, follow_redirects=False)
    assert stale.status_code == 401
    fresh = client.post("/login/admin", data={"email": OWNER, "password": "newer-password-1"}, follow_redirects=False)
    assert fresh.status_code == 303


def test_activity_rows_are_written_and_masked(client, monkeypatch):
    _ready(monkeypatch)
    client.post("/login", data={"email": "robin@example.test", "phone": ID_A})
    blob = " ".join(row.get("detail", "") + row.get("target", "") for row in list_activity())
    assert ID_A not in blob
    assert "****" in blob
    client.post("/login/admin", data={"email": OWNER, "password": "wrong-password"}, follow_redirects=False)
    rows = list_activity()
    assert any(row["action"] == "designer_code_request" for row in rows)
    assert any(row["action"] == "admin_login" and row["result"] == "failed" for row in rows)
    for row in rows:
        joined = " ".join(row.values()).lower()
        assert "password" not in joined
        assert OWNER_PASSWORD not in joined


def test_accounts_and_activity_require_admin(client, monkeypatch):
    _ready(monkeypatch)
    for path in ("/admin/accounts", "/admin/activity"):
        denied = client.get(path, headers={"Accept": "application/json"}, follow_redirects=False)
        assert denied.status_code == 401
        page = client.get(path, headers=BROWSER, follow_redirects=False)
        assert page.status_code == 303
    client.post("/login", data={"email": "robin@example.test", "phone": ID_A})
    from app.claim_mail import sent_messages as mail

    code = mail()[-1]["body"].split("code is ", 1)[1].split(".", 1)[0]
    client.post("/login/code", data={"code": code}, follow_redirects=False)
    blocked = client.get("/admin/accounts", headers=BROWSER, follow_redirects=False)
    assert blocked.status_code == 303
    assert blocked.headers["location"] == "/id"


def test_old_admin_code_urls_redirect_to_login(client, monkeypatch):
    _ready(monkeypatch)
    code_page = client.get("/login/code", follow_redirects=False)
    assert code_page.status_code == 200
    assert "Enter the code" in code_page.text
    leftover = client.get("/admin/login/code", follow_redirects=False)
    assert leftover.status_code == 301
    assert leftover.headers["location"] == "/login/admin"


def test_designer_flow_still_requires_phone(client, monkeypatch):
    _ready(monkeypatch)
    monkeypatch.setenv("CLAIM_LINK_SECRET", "claim-link-secret-for-tests")
    page = client.get("/login")
    assert 'name="phone"' in page.text
    assert "required" in page.text
    sent = client.post("/login", data={"email": "robin@example.test", "phone": ID_A})
    assert sent.status_code == 200
    assert "code is on its way" in sent.text
    stored = find_admin(OWNER)
    assert stored is not None
    assert stored.get("password_hash", "").startswith("scrypt$")
    assert OWNER_PASSWORD not in stored.get("password_hash", "")


def test_password_minimum_is_eight_characters():
    assert password_problem("shortpw", "shortpw") == "Use at least 8 characters."
    assert password_problem("lucky8ok", "lucky8ok") == ""
    assert password_problem("password1234", "password1234") == "That password is too common. Choose a different one."
    assert password_problem("lucky8ok", "lucky8o!") == "The two passwords do not match."


def test_seven_char_password_is_rejected_and_eight_char_is_accepted(client, monkeypatch):
    _ready(monkeypatch)
    add_admin(email=ADMIN, name="Eden", created_by=OWNER)
    client.post("/login/admin", data={"email": OWNER, "password": OWNER_PASSWORD}, follow_redirects=False)
    sent = client.post("/admin/accounts/reset", data={"email": ADMIN}, follow_redirects=False)
    assert sent.status_code == 303
    token = _token_from_mail()
    page = client.get(f"/login/set-password?token={token}")
    assert page.status_code == 200
    assert "at least 8 characters" in page.text
    assert 'minlength="8"' in page.text
    assert 'minlength="12"' not in page.text

    short = client.post(
        "/login/set-password",
        data={"token": token, "password": "shortpw", "confirm": "shortpw"},
        follow_redirects=False,
    )
    assert short.status_code == 400
    assert "Use at least 8 characters." in short.text

    common = client.post(
        "/login/set-password",
        data={"token": token, "password": "password1234", "confirm": "password1234"},
        follow_redirects=False,
    )
    assert common.status_code == 400
    assert "too common" in common.text

    mismatch = client.post(
        "/login/set-password",
        data={"token": token, "password": "lucky8ok", "confirm": "lucky8o!"},
        follow_redirects=False,
    )
    assert mismatch.status_code == 400
    assert "do not match" in mismatch.text

    saved = client.post(
        "/login/set-password",
        data={"token": token, "password": "lucky8ok", "confirm": "lucky8ok"},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    client.post("/logout", follow_redirects=False)
    signed_in = client.post("/login/admin", data={"email": ADMIN, "password": "lucky8ok"}, follow_redirects=False)
    assert signed_in.status_code == 303
    account = client.get("/admin/account")
    assert account.status_code == 200
    assert 'minlength="8"' in account.text
    assert 'minlength="12"' not in account.text

    too_short = client.post(
        "/admin/account/password",
        data={"current": "lucky8ok", "password": "shortpw", "confirm": "shortpw"},
        follow_redirects=False,
    )
    assert too_short.status_code == 400
    assert "Use at least 8 characters." in too_short.text

    changed = client.post(
        "/admin/account/password",
        data={"current": "lucky8ok", "password": "lucky8no", "confirm": "lucky8no"},
        follow_redirects=False,
    )
    assert changed.status_code == 303
    client.post("/logout", follow_redirects=False)
    again = client.post("/login/admin", data={"email": ADMIN, "password": "lucky8no"}, follow_redirects=False)
    assert again.status_code == 303
