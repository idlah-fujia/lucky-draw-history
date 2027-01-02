"""Absolute 24-hour lifetime and 60-minute idle timeout for admin and designer sessions."""

from __future__ import annotations

from app.activity import list_activity
from app.admin_session import ADMIN_COOKIE, issue_admin_session
from app.claim_mail import sent_messages, set_mail_sender
from app.claim_sheet import MemoryClaimBackend, set_claim_backend
from app.id_session import ID_COOKIE, issue_id_session
from app.session import _sign
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD
from tests.test_spin import ENTRY_HEADER, ID_A, _entry, _events

BROWSER = {"Accept": "text/html,application/xhtml+xml"}
IDLE_MSG = "You were signed out after 1 hour of inactivity."
EXPIRED_MSG = "Your sign-in expired after 24 hours. Please sign in again."
START = 1_800_000_000


def _clock(monkeypatch, start: int = START) -> dict[str, int]:
    clock = {"t": start}
    monkeypatch.setattr("app.session_ttl.now", lambda: clock["t"])
    return clock


def _sheet():
    backend = MemoryClaimBackend(entries=[ENTRY_HEADER, _entry()], events=_events(), claims=[])
    set_claim_backend(backend)
    return backend


def _admin_login(client):
    response = client.post(
        "/login/admin",
        data={"email": OWNER_EMAIL, "password": OWNER_PASSWORD},
        follow_redirects=False,
    )
    assert response.status_code == 303
    return response


def _designer_login(client, monkeypatch):
    monkeypatch.setenv("CLAIM_LINK_SECRET", "claim-link-secret-for-tests")
    _sheet()
    set_mail_sender(lambda _message: None)
    client.post("/login", data={"email": "robin@example.test", "phone": ID_A})
    code = sent_messages()[-1]["body"].split("code is ", 1)[1].split(".", 1)[0]
    verified = client.post("/login/code", data={"code": code, "next": "/id"}, follow_redirects=False)
    assert verified.status_code == 303
    return verified


def _cookie_max_age(response, name: str) -> int:
    header = response.headers.get("set-cookie") or ""
    cookies = response.headers.get_list("set-cookie") if hasattr(response.headers, "get_list") else [header]
    for item in cookies:
        if item.lower().startswith(name.lower() + "="):
            for part in item.split(";"):
                if part.strip().lower().startswith("max-age="):
                    return int(part.split("=", 1)[1])
    raise AssertionError(f"no Max-Age for {name} in {cookies}")


def test_root_and_admin_still_send_unsigned_visitors_to_the_right_login(client):
    root = client.get("/", headers=BROWSER, follow_redirects=False)
    assert root.status_code == 303
    assert root.headers["location"] == "/login"
    admin = client.get("/admin", headers=BROWSER, follow_redirects=False)
    assert admin.status_code == 303
    assert admin.headers["location"] == "/login/admin?next=/admin"
    accounts = client.get("/admin/accounts", headers=BROWSER, follow_redirects=False)
    assert accounts.headers["location"] == "/login/admin?next=/admin/accounts"


def test_signed_in_admin_can_open_admin_pages(client):
    _admin_login(client)
    page = client.get("/admin", headers=BROWSER)
    assert page.status_code == 200
    assert "Lucky Draw History" in page.text
    assert 'data-idle-logout="1"' in page.text
    assert 'data-idle-login="/login/admin"' in page.text


def test_login_cookies_last_at_most_one_day(client, monkeypatch):
    admin = _admin_login(client)
    assert _cookie_max_age(admin, ADMIN_COOKIE) <= 24 * 60 * 60
    designer = _designer_login(client, monkeypatch)
    assert _cookie_max_age(designer, ID_COOKIE) <= 24 * 60 * 60


def test_admin_idle_timeout_redirects_to_admin_login(client, monkeypatch):
    clock = _clock(monkeypatch)
    _admin_login(client)
    clock["t"] += 61 * 60
    response = client.get("/admin", headers=BROWSER, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login/admin?next=/admin&reason=idle"
    page = client.get(response.headers["location"])
    assert page.status_code == 200
    assert IDLE_MSG in page.text
    actions = [row["action"] for row in list_activity()]
    assert "session_expired" in actions


def test_designer_idle_timeout_redirects_to_designer_login(client, monkeypatch):
    clock = _clock(monkeypatch)
    _designer_login(client, monkeypatch)
    clock["t"] += 61 * 60
    response = client.get("/id", headers=BROWSER, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/id&reason=idle"
    page = client.get("/login?next=/id&reason=idle")
    assert page.status_code == 200
    assert IDLE_MSG in page.text
    actions = [row["action"] for row in list_activity()]
    assert "session_expired" in actions


def test_admin_activity_refresh_keeps_session_alive(client, monkeypatch):
    clock = _clock(monkeypatch)
    _admin_login(client)
    clock["t"] += 50 * 60
    assert client.get("/admin", headers=BROWSER).status_code == 200
    clock["t"] += 50 * 60
    assert client.get("/admin", headers=BROWSER).status_code == 200
    ping = client.get("/session/ping")
    assert ping.status_code == 204


def test_designer_activity_refresh_keeps_session_alive(client, monkeypatch):
    clock = _clock(monkeypatch)
    _designer_login(client, monkeypatch)
    clock["t"] += 50 * 60
    assert client.get("/id", headers=BROWSER).status_code == 200
    clock["t"] += 50 * 60
    assert client.get("/id", headers=BROWSER).status_code == 200


def _keep_active(client, clock, path: str, until: int) -> None:
    while clock["t"] + 50 * 60 < until:
        clock["t"] += 50 * 60
        assert client.get(path, headers=BROWSER).status_code == 200


def test_admin_absolute_lifetime_expires_even_with_activity(client, monkeypatch):
    clock = _clock(monkeypatch)
    _admin_login(client)
    _keep_active(client, clock, "/admin", START + 24 * 60 * 60)
    clock["t"] = START + 24 * 60 * 60
    response = client.get("/admin/accounts", headers=BROWSER, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login/admin?next=/admin/accounts&reason=expired"
    page = client.get("/login/admin?reason=expired")
    assert EXPIRED_MSG in page.text


def test_designer_absolute_lifetime_expires_even_with_activity(client, monkeypatch):
    clock = _clock(monkeypatch)
    _designer_login(client, monkeypatch)
    _keep_active(client, clock, "/id", START + 24 * 60 * 60)
    clock["t"] = START + 24 * 60 * 60
    response = client.get("/id", headers=BROWSER, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/id&reason=expired"


def test_legacy_admin_and_designer_cookies_are_treated_as_expired(client, monkeypatch):
    monkeypatch.setenv("CLAIM_LINK_SECRET", "claim-link-secret-for-tests")
    _sheet()
    legacy_admin = _sign(f"admin:{OWNER_EMAIL}:owner:0:1:{START + 99999}".encode("utf-8"))
    client.cookies.set(ADMIN_COOKIE, legacy_admin)
    admin = client.get("/admin", headers=BROWSER, follow_redirects=False)
    assert admin.status_code == 303
    assert "reason=legacy" in admin.headers["location"]
    assert admin.headers["location"].startswith("/login/admin?")
    client.cookies.clear()
    legacy_id = _sign(f"id:robin@example.test:{ID_A}:{START + 99999}".encode("utf-8"))
    client.cookies.set(ID_COOKIE, legacy_id)
    designer = client.get("/id", headers=BROWSER, follow_redirects=False)
    assert designer.status_code == 303
    assert designer.headers["location"] == "/login?next=/id&reason=legacy"
    page = client.get("/login?reason=legacy")
    assert EXPIRED_MSG in page.text


def test_env_overrides_change_idle_window(client, monkeypatch):
    monkeypatch.setenv("SESSION_IDLE_MINUTES", "15")
    clock = _clock(monkeypatch)
    _admin_login(client)
    clock["t"] += 16 * 60
    response = client.get("/admin", headers=BROWSER, follow_redirects=False)
    assert response.status_code == 303
    assert "reason=idle" in response.headers["location"]
    page = client.get("/login/admin?reason=idle")
    assert "15 minutes of inactivity" in page.text
