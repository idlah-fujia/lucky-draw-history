"""Security checks: the whole app needs a server-side sign-in, and fails closed."""

import base64

import pytest

from app.ratelimit import login_limiter
from app.session import SESSION_COOKIE
from tests.conftest import ROWS

BROWSER = {"Accept": "text/html,application/xhtml+xml"}
PASSWORD = "test-admin-password"
SECRETS = ("Pat Lee", "Jo Tan", "33334444", "77778888", "Oak voucher", "Robin Ash", "Kai Moss", "North Studio")

PROTECTED_GETS = ["/", "/admin", "/admin?event=all", "/results", "/lookup", "/admin/", "/admin/refresh", "/api/wins", "/export.csv"]
PROTECTED_POSTS = ["/lookup", "/lookup/clear", "/admin/refresh", "/admin", "/results"]


def assert_no_data(response):
    for secret in SECRETS:
        assert secret not in response.text, secret


def assert_headers(response):
    assert response.headers.get("cache-control") == "no-store", (response.request.url, response.status_code)
    assert response.headers.get("x-robots-tag") == "noindex, nofollow", (response.request.url, response.status_code)


def sign_in(client, path="/login"):
    response = client.post(path, data={"password": PASSWORD}, follow_redirects=False)
    assert response.status_code == 303
    return response


@pytest.mark.parametrize("path", PROTECTED_GETS)
def test_unauthenticated_browser_get_redirects_to_login(client, path):
    response = client.get(path, headers=BROWSER, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")
    assert_no_data(response)
    assert_headers(response)


@pytest.mark.parametrize("path", PROTECTED_GETS)
def test_unauthenticated_non_html_get_is_401(client, path):
    response = client.get(path, headers={"Accept": "application/json"}, follow_redirects=False)
    assert response.status_code == 401
    assert_no_data(response)
    assert_headers(response)


@pytest.mark.parametrize("path", PROTECTED_POSTS)
def test_unauthenticated_post_is_401(client, path):
    response = client.post(path, data={"phone": "11112222"}, headers=BROWSER, follow_redirects=False)
    assert response.status_code == 401
    assert_no_data(response)
    assert_headers(response)
    assert "ldh_phone" not in response.cookies


def test_unauthenticated_head_admin_is_blocked(client):
    response = client.head("/admin", follow_redirects=False)
    assert response.status_code in (303, 401)
    assert_no_data(response)


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"])
def test_docs_are_disabled(client, path):
    for headers in ({}, BROWSER):
        response = client.get(path, headers=headers, follow_redirects=False)
        assert response.status_code == 404
        assert_headers(response)
    sign_in(client)
    assert client.get(path).status_code == 404


def test_public_paths_carry_headers_and_no_data(client):
    for path in ["/login", "/admin/login", "/healthz", "/robots.txt", "/static/style.css", "/favicon.ico"]:
        response = client.get(path)
        assert response.status_code in (200, 204), path
        assert_headers(response)
        assert_no_data(response)
    assert client.get("/healthz").json() == {"ok": True}
    assert "Disallow: /" in client.get("/robots.txt").text


def test_login_sets_httponly_lax_session_cookie(client):
    response = sign_in(client)
    cookie = response.headers.get("set-cookie", "")
    assert SESSION_COOKIE in cookie
    assert "httponly" in cookie.lower()
    assert "samesite=lax" in cookie.lower()
    assert_headers(response)


def test_login_page_over_https_sets_secure_cookie(client):
    response = client.post("/login", data={"password": PASSWORD}, headers={"X-Forwarded-Proto": "https"}, follow_redirects=False)
    assert "secure" in response.headers.get("set-cookie", "").lower()


def test_signed_in_user_can_use_lookup_and_admin(client):
    sign_in(client)
    home = client.get("/")
    assert home.status_code == 200
    assert 'name="phone"' in home.text
    assert_no_data(home)
    assert_headers(home)
    admin = client.get("/admin")
    assert admin.status_code == 200
    assert "Pat Lee" in admin.text
    assert_headers(admin)
    lookup = client.post("/lookup", data={"phone": "11112222"}, follow_redirects=False)
    assert lookup.status_code == 303
    results = client.get("/results")
    assert results.status_code == 200
    assert "Oak voucher" in results.text
    assert "Jo Tan" not in results.text


def test_admin_login_alias_still_works(client):
    sign_in(client, "/admin/login")
    assert client.get("/admin").status_code == 200


def test_login_next_returns_to_requested_page_but_not_offsite(client):
    response = client.post("/login", data={"password": PASSWORD, "next": "/admin"}, follow_redirects=False)
    assert response.headers["location"] == "/admin"
    client.cookies.clear()
    response = client.post("/login", data={"password": PASSWORD, "next": "https://evil.example/"}, follow_redirects=False)
    assert response.headers["location"] == "/"
    client.cookies.clear()
    response = client.post("/login", data={"password": PASSWORD, "next": "//evil.example/"}, follow_redirects=False)
    assert response.headers["location"] == "/"


def test_logout_clears_session(client):
    sign_in(client)
    assert client.get("/admin").status_code == 200
    out = client.post("/logout", follow_redirects=False)
    assert out.status_code == 303
    assert out.headers["location"] == "/login"
    assert_headers(out)
    after = client.get("/admin", headers={"Accept": "application/json"}, follow_redirects=False)
    assert after.status_code == 401
    assert_no_data(after)
    client.cookies.clear()
    sign_in(client)
    client.post("/admin/logout", follow_redirects=False)
    assert client.get("/", headers={"Accept": "application/json"}).status_code == 401


def test_tampered_session_cookie_is_rejected(client):
    sign_in(client)
    token = client.cookies.get(SESSION_COOKIE)
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, token[:-2] + ("00" if not token.endswith("00") else "11"))
    assert client.get("/admin", headers={"Accept": "application/json"}).status_code == 401
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, "admin")
    assert client.get("/", headers={"Accept": "application/json"}).status_code == 401


def test_basic_auth_with_env_password(client):
    good = base64.b64encode(f"admin:{PASSWORD}".encode()).decode()
    ok = client.get("/admin", headers={"Authorization": f"Basic {good}"})
    assert ok.status_code == 200
    assert "Pat Lee" in ok.text
    bad = base64.b64encode(b"admin:wrong").decode()
    nope = client.get("/admin", headers={"Authorization": f"Basic {bad}", "Accept": "application/json"})
    assert nope.status_code == 401
    assert_no_data(nope)


def test_basic_auth_username_when_configured(client, monkeypatch):
    monkeypatch.setenv("ADMIN_USERNAME", "staff")
    wrong_user = base64.b64encode(f"other:{PASSWORD}".encode()).decode()
    assert client.get("/admin", headers={"Authorization": f"Basic {wrong_user}", "Accept": "application/json"}).status_code == 401
    right = base64.b64encode(f"staff:{PASSWORD}".encode()).decode()
    assert client.get("/admin", headers={"Authorization": f"Basic {right}"}).status_code == 200


def test_login_is_rate_limited(client):
    login_limiter.reset()
    for _ in range(10):
        client.post("/login", data={"password": "nope"})
    blocked = client.post("/login", data={"password": PASSWORD})
    assert blocked.status_code == 429
    assert SESSION_COOKIE not in blocked.cookies
    login_limiter.reset()


def test_wrong_password_rejected(client):
    response = client.post("/login", data={"password": "nope"}, follow_redirects=False)
    assert response.status_code == 401
    assert SESSION_COOKIE not in response.cookies
    assert_headers(response)


@pytest.mark.parametrize("unset", ["missing", "empty"])
def test_fail_closed_when_password_not_configured(client, monkeypatch, unset):
    # Sign in first while the password exists, then remove it: the old session must stop working too.
    sign_in(client)
    assert client.get("/admin").status_code == 200
    if unset == "missing":
        monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    else:
        monkeypatch.setenv("ADMIN_PASSWORD", "   ")
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    for path in ["/", "/admin", "/results"]:
        api = client.get(path, headers={"Accept": "application/json"}, follow_redirects=False)
        assert api.status_code in (401, 503)
        assert_no_data(api)
        page = client.get(path, headers=BROWSER, follow_redirects=False)
        assert page.status_code == 303
        assert_no_data(page)
    assert client.post("/lookup", data={"phone": "11112222"}).status_code in (401, 503)
    good = base64.b64encode(b"admin:").decode()
    assert client.get("/admin", headers={"Authorization": f"Basic {good}", "Accept": "application/json"}).status_code in (401, 503)
    for attempt in ("", PASSWORD, "   "):
        login = client.post("/login", data={"password": attempt}, follow_redirects=False)
        assert login.status_code == 503
        assert SESSION_COOKIE not in login.cookies
    page = client.get("/login")
    assert "not set up" in page.text


def test_app_password_fallback(client, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("APP_PASSWORD", "fallback-password")
    response = client.post("/login", data={"password": "fallback-password"}, follow_redirects=False)
    assert response.status_code == 303
    assert client.get("/admin").status_code == 200


def test_password_change_invalidates_old_sessions(client, monkeypatch):
    sign_in(client)
    assert client.get("/admin").status_code == 200
    monkeypatch.setenv("ADMIN_PASSWORD", "a-new-password")
    assert client.get("/admin", headers={"Accept": "application/json"}).status_code == 401


def test_blank_form_behaviour_kept_after_sign_in(client):
    sign_in(client)
    client.post("/lookup", data={"phone": "11112222"}, follow_redirects=False)
    assert "Oak voucher" in client.get("/results").text
    home = client.get("/")
    assert home.status_code == 200
    assert "Oak voucher" not in home.text
    again = client.get("/results", follow_redirects=False)
    assert again.status_code == 303
    assert again.headers["location"] == "/"


def test_rows_fixture_present():
    assert len(ROWS) == 2
