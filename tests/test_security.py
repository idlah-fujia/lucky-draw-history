"""Security checks: the whole app needs a server-side sign-in, and fails closed."""

import logging
import subprocess
from pathlib import Path

import pytest

from app.ratelimit import login_limiter, lookup_limiter
from app.admin_session import ADMIN_COOKIE
from app.session import PHONE_MAX_AGE, SESSION_COOKIE
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, ROWS, ensure_test_admin

ROOT = Path(__file__).resolve().parents[1]

BROWSER = {"Accept": "text/html,application/xhtml+xml"}
PASSWORD = OWNER_PASSWORD
SECRETS = ("Pat Lee", "Jo Tan", "33334444", "77778888", "Oak voucher", "Robin Ash", "Kai Moss", "North Studio")

PROTECTED_GETS = ["/", "/admin", "/admin?event=all", "/results", "/lookup", "/admin/", "/admin/refresh", "/api/wins", "/export.csv"]
PROTECTED_POSTS = ["/lookup", "/lookup/clear", "/admin/refresh", "/admin", "/results"]


def assert_no_data(response):
    for secret in SECRETS:
        assert secret not in response.text, secret


def assert_headers(response):
    assert response.headers.get("cache-control") == "no-store", (response.request.url, response.status_code)
    assert response.headers.get("x-robots-tag") == "noindex, nofollow", (response.request.url, response.status_code)


def sign_in(client, path="/login/admin"):
    ensure_test_admin()
    response = client.post(path, data={"email": OWNER_EMAIL, "password": PASSWORD}, follow_redirects=False)
    assert response.status_code == 303
    return response


@pytest.mark.parametrize("path", PROTECTED_GETS)
def test_unauthenticated_browser_get_redirects_to_login(client, path):
    response = client.get(path, headers=BROWSER, follow_redirects=False)
    assert response.status_code == 303
    if path in ("/", ""):
        assert response.headers["location"] == "/login"
    else:
        assert response.headers["location"].startswith("/login/admin")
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
    for path in ["/login", "/login/code", "/login/admin", "/admin/login", "/healthz", "/robots.txt", "/favicon.ico"]:
        response = client.get(path)
        assert response.status_code in (200, 204), path
        assert_headers(response)
        assert_no_data(response)
    css = client.get("/static/style.css")
    assert css.status_code == 200
    assert "max-age=" in (css.headers.get("cache-control") or "")
    assert css.headers.get("x-robots-tag") == "noindex, nofollow"
    assert_no_data(css)
    assert client.get("/healthz").json() == {"ok": True}
    assert "Disallow: /" in client.get("/robots.txt").text


def test_login_sets_httponly_lax_session_cookie(client):
    response = sign_in(client)
    cookie = response.headers.get("set-cookie", "")
    assert ADMIN_COOKIE in cookie
    assert "httponly" in cookie.lower()
    assert "samesite=lax" in cookie.lower()
    assert_headers(response)


def test_login_page_over_https_sets_secure_cookie(client):
    response = client.post("/login/admin", data={"email": OWNER_EMAIL, "password": PASSWORD}, headers={"X-Forwarded-Proto": "https"}, follow_redirects=False)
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
    response = client.post("/login/admin", data={"email": OWNER_EMAIL, "password": PASSWORD, "next": "/admin"}, follow_redirects=False)
    assert response.headers["location"] == "/admin"
    client.cookies.clear()
    response = client.post("/login/admin", data={"email": OWNER_EMAIL, "password": PASSWORD, "next": "https://evil.example/"}, follow_redirects=False)
    assert response.headers["location"] == "/"
    client.cookies.clear()
    response = client.post("/login/admin", data={"email": OWNER_EMAIL, "password": PASSWORD, "next": "//evil.example/"}, follow_redirects=False)
    assert response.headers["location"] == "/"


def test_logout_clears_session(client):
    sign_in(client)
    assert client.get("/admin").status_code == 200
    out = client.post("/logout", follow_redirects=False)
    assert out.status_code == 303
    assert out.headers["location"] == "/login/admin"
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
    token = client.cookies.get(ADMIN_COOKIE)
    client.cookies.clear()
    client.cookies.set(ADMIN_COOKIE, token[:-2] + ("00" if not token.endswith("00") else "11"))
    assert client.get("/admin", headers={"Accept": "application/json"}).status_code == 401
    client.cookies.clear()
    client.cookies.set(ADMIN_COOKIE, "admin")
    assert client.get("/", headers={"Accept": "application/json"}).status_code == 401


def test_http_basic_auth_is_removed(client):
    import base64

    good = base64.b64encode(f"admin:{PASSWORD}".encode()).decode()
    response = client.get("/admin", headers={"Authorization": f"Basic {good}", "Accept": "application/json"})
    assert response.status_code == 401
    assert_no_data(response)
    assert "www-authenticate" not in {key.lower() for key in response.headers.keys()}
    blank_user = base64.b64encode(f":{PASSWORD}".encode()).decode()
    blank = client.get("/admin", headers={"Authorization": f"Basic {blank_user}", "Accept": "application/json"})
    assert blank.status_code == 401
    assert_no_data(blank)


def test_login_is_rate_limited(client):
    login_limiter.reset()
    for _ in range(10):
        client.post("/login/admin", data={"password": "nope"})
    blocked = client.post("/login/admin", data={"email": OWNER_EMAIL, "password": PASSWORD})
    assert blocked.status_code == 429
    assert ADMIN_COOKIE not in blocked.cookies
    login_limiter.reset()


def test_wrong_password_rejected(client):
    response = client.post("/login/admin", data={"password": "nope"}, follow_redirects=False)
    assert response.status_code == 401
    assert ADMIN_COOKIE not in response.cookies
    assert_headers(response)


@pytest.mark.parametrize("unset", ["missing", "empty"])
def test_fail_closed_when_owner_emails_not_configured(client, monkeypatch, unset):
    sign_in(client)
    assert client.get("/admin").status_code == 200
    if unset == "missing":
        monkeypatch.delenv("ADMIN_OWNER_EMAILS", raising=False)
    else:
        monkeypatch.setenv("ADMIN_OWNER_EMAILS", "   ")
    client.cookies.clear()
    for path in ["/", "/admin", "/results"]:
        api = client.get(path, headers={"Accept": "application/json"}, follow_redirects=False)
        assert api.status_code in (401, 503)
        assert_no_data(api)
        page = client.get(path, headers=BROWSER, follow_redirects=False)
        assert page.status_code == 303
        assert_no_data(page)
    page = client.get("/login/admin")
    assert "not set up" in page.text
    root = client.get("/", headers=BROWSER, follow_redirects=False)
    assert root.status_code == 303
    assert root.headers["location"] == "/login"


def test_shared_admin_password_no_longer_signs_in(client, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "fallback-password")
    monkeypatch.setenv("ADMIN_PASSWORD_LOGIN", "1")
    monkeypatch.setenv("APP_PASSWORD", "fallback-password")
    response = client.post("/login/admin", data={"password": "fallback-password"}, follow_redirects=False)
    assert response.status_code == 401
    assert ADMIN_COOKIE not in response.cookies
    page = client.get("/login/admin")
    assert "Break-glass" not in page.text
    assert "break-glass" not in page.text.lower()
    assert 'href="/login"' in page.text


def test_password_change_invalidates_old_sessions(client, monkeypatch):
    sign_in(client)
    assert client.get("/admin").status_code == 200
    from app.admin_store import set_password

    set_password(OWNER_EMAIL, "newer-admin-password")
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


def test_cookie_jar_files_are_not_tracked_and_are_ignored():
    tracked = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
    assert "cj" not in tracked
    assert "cj2" not in tracked
    ignored = subprocess.check_output(["git", "check-ignore", "-v", "cj", "cj2", "cookies.txt"], cwd=ROOT, text=True)
    assert "cj" in ignored
    assert "cj2" in ignored
    assert "cookies.txt" in ignored
    encrypted = [
        "data/supabase_key.enc.b64.txt",
        "data/pre_renocode.csv.enc.b64.txt",
        "data/designer_constants.json.enc.b64.txt",
    ]
    for path in encrypted:
        assert path in tracked
        assert (ROOT / path).is_file()


def test_hsts_header_on_https_requests(client):
    http = client.get("/login")
    assert "strict-transport-security" not in {key.lower() for key in http.headers.keys()}
    https = client.get("/login", headers={"X-Forwarded-Proto": "https"})
    assert https.headers.get("strict-transport-security") == "max-age=31536000; includeSubDomains"
    assert_headers(https)


def test_lookup_cookie_lasts_five_minutes(client):
    sign_in(client)
    started = client.post("/lookup", data={"phone": "11112222"}, follow_redirects=False)
    cookie = started.headers.get("set-cookie", "")
    assert "ldh_phone" in cookie
    assert f"Max-Age={PHONE_MAX_AGE}" in cookie or f"max-age={PHONE_MAX_AGE}" in cookie.lower()
    assert PHONE_MAX_AGE == 300


def test_login_form_includes_csrf_token(client):
    page = client.get("/login")
    assert 'name="csrf_token"' in page.text
    assert "ldh_csrf" in page.cookies or "ldh_csrf" in client.cookies


def test_csrf_rejects_missing_token_and_cross_site_posts(client):
    client.get("/login")
    missing = client.post("/login/admin", data={"email": OWNER_EMAIL, "password": PASSWORD}, skip_csrf=True, follow_redirects=False)
    assert missing.status_code == 403
    assert ADMIN_COOKIE not in missing.cookies
    token = client.cookies.get("ldh_csrf")
    wrong = client.post(
        "/login/admin",
        data={"email": OWNER_EMAIL, "password": PASSWORD, "csrf_token": "not-the-token"},
        skip_csrf=True,
        follow_redirects=False,
    )
    assert wrong.status_code == 403
    cross = client.post(
        "/login/admin",
        data={"email": OWNER_EMAIL, "password": PASSWORD, "csrf_token": token},
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        skip_csrf=True,
        follow_redirects=False,
    )
    assert cross.status_code == 403
    assert ADMIN_COOKIE not in cross.cookies


def test_csrf_accepts_same_origin_tokenized_login_and_lookup(client):
    client.get("/login")
    token = client.cookies.get("ldh_csrf")
    login = client.post(
        "/login/admin",
        data={"email": OWNER_EMAIL, "password": PASSWORD, "csrf_token": token},
        headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
        skip_csrf=True,
        follow_redirects=False,
    )
    assert login.status_code == 303
    lookup = client.post(
        "/lookup",
        data={"phone": "11112222", "csrf_token": client.cookies.get("ldh_csrf")},
        headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
        skip_csrf=True,
        follow_redirects=False,
    )
    assert lookup.status_code == 303
    assert lookup.headers["location"] == "/results"
    clear = client.post("/lookup/clear", follow_redirects=False)
    assert clear.status_code == 303
    refreshed_login = client.post("/logout", follow_redirects=False)
    assert refreshed_login.status_code == 303


def test_csrf_accepts_null_origin_from_noreferrer_browsers(client):
    client.get("/login")
    token = client.cookies.get("ldh_csrf")
    response = client.post(
        "/login/admin",
        data={"email": OWNER_EMAIL, "password": PASSWORD, "csrf_token": token},
        headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"},
        skip_csrf=True,
        follow_redirects=False,
    )
    assert response.status_code == 303
    blocked = client.post(
        "/logout",
        data={"csrf_token": client.cookies.get("ldh_csrf")},
        headers={"Origin": "null", "Sec-Fetch-Site": "cross-site"},
        skip_csrf=True,
        follow_redirects=False,
    )
    assert blocked.status_code == 403


def test_csrf_accepts_render_forwarded_https_origin(client):
    client.get("/login")
    token = client.cookies.get("ldh_csrf")
    response = client.post(
        "/login/admin",
        data={"email": OWNER_EMAIL, "password": PASSWORD, "csrf_token": token},
        headers={
            "Origin": "https://history.renofiesta.sg",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "history.renofiesta.sg",
            "Sec-Fetch-Site": "same-origin",
        },
        skip_csrf=True,
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_viewer_can_lookup_but_not_open_admin(client, monkeypatch):
    monkeypatch.setenv("VIEWER_PASSWORD", "test-viewer-password")
    response = client.post("/login/admin", data={"password": "test-viewer-password"}, follow_redirects=False)
    assert response.status_code == 303
    home = client.get("/")
    assert home.status_code == 200
    assert 'name="phone"' in home.text
    lookup = client.post("/lookup", data={"phone": "11112222"}, follow_redirects=False)
    assert lookup.status_code == 303
    results = client.get("/results")
    assert results.status_code == 200
    assert "Oak voucher" in results.text
    assert "Jo Tan" not in results.text
    admin = client.get("/admin", headers={"Accept": "application/json"})
    assert admin.status_code == 403
    assert_no_data(admin)
    page = client.get("/admin", headers=BROWSER)
    assert page.status_code == 403
    assert "Pat Lee" not in page.text
    refresh = client.post("/admin/refresh", headers={"Accept": "application/json"})
    assert refresh.status_code == 403
    sealed = client.post("/lookup", data={"phone": "33334444"}, follow_redirects=False)
    assert sealed.status_code == 403
    assert "Sealed records" in sealed.text


def test_viewer_password_opens_lookup_only(client, monkeypatch):
    monkeypatch.setenv("VIEWER_PASSWORD", "test-viewer-password")
    login = client.post("/login/admin", data={"password": "test-viewer-password"}, follow_redirects=False)
    assert login.status_code == 303
    assert ADMIN_COOKIE not in login.cookies
    page = client.get("/", headers=BROWSER, follow_redirects=False)
    assert page.status_code == 200


def test_owner_password_still_grants_admin(client, monkeypatch):
    monkeypatch.setenv("VIEWER_PASSWORD", "test-viewer-password")
    sign_in(client)
    assert client.get("/admin").status_code == 200
    refresh = client.post("/admin/refresh", follow_redirects=False)
    assert refresh.status_code == 303


def test_audit_log_records_access_without_pii(client, caplog):
    caplog.set_level(logging.INFO, logger="lucky_draw.audit")
    sign_in(client)
    client.post("/lookup", data={"phone": "11112222"}, follow_redirects=False)
    client.get("/results?q=Pat")
    text = caplog.text
    assert "event=login" in text
    assert "event=lookup" in text
    assert "role=admin" in text
    assert "path=/lookup" in text
    assert "path=/results" in text
    for secret in SECRETS:
        assert secret not in text
    assert "11112222" not in text
    assert "password" not in text.lower()
    assert "ldh_session" not in text
    assert "q=Pat" not in text
    assert "duration_ms=" in text


def test_cf_connecting_ip_is_ignored_until_flag_enabled(client, monkeypatch):
    sign_in(client)
    lookup_limiter.reset()
    for _ in range(10):
        response = client.post(
            "/lookup",
            data={"phone": "12121212"},
            headers={"CF-Connecting-IP": "9.9.9.9", "X-Forwarded-For": "10.2.2.2"},
            follow_redirects=False,
        )
        assert response.status_code == 303
    blocked = client.post(
        "/lookup",
        data={"phone": "12121212"},
        headers={"CF-Connecting-IP": "8.8.8.8", "X-Forwarded-For": "10.2.2.2"},
        follow_redirects=False,
    )
    assert blocked.status_code == 429
    lookup_limiter.reset()
    monkeypatch.setenv("TRUST_CF_CONNECTING_IP", "1")
    for _ in range(10):
        response = client.post(
            "/lookup",
            data={"phone": "12121212"},
            headers={"CF-Connecting-IP": "9.9.9.9", "X-Forwarded-For": "10.2.2.2"},
            follow_redirects=False,
        )
        assert response.status_code == 303
    other = client.post(
        "/lookup",
        data={"phone": "12121212"},
        headers={"CF-Connecting-IP": "8.8.8.8", "X-Forwarded-For": "10.2.2.2"},
        follow_redirects=False,
    )
    assert other.status_code == 303
    lookup_limiter.reset()
