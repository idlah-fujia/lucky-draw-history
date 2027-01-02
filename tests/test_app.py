import pytest

from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, ROWS, ensure_test_admin


def sign_in(client):
    ensure_test_admin()
    response = client.post("/login/admin", data={"email": OWNER_EMAIL, "password": OWNER_PASSWORD}, follow_redirects=False)
    assert response.status_code == 303
    return response


BROWSER = {"Accept": "text/html,application/xhtml+xml"}


OTHER = ("Jo Tan", "60 grab", "55556666", "South Studio")


def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_admin_requires_login(client):
    response = client.get("/admin", headers=BROWSER, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login/admin")
    page = client.get("/admin", headers=BROWSER, follow_redirects=True)
    assert "Pat Lee" not in page.text
    assert "Oak voucher" not in page.text
    assert "Sign in" in page.text


def test_admin_rejects_bad_password(client):
    response = client.post("/admin/login", data={"email": "owner@example.test", "password": "nope"}, follow_redirects=False)
    assert response.status_code == 401
    assert "That email or password is not correct." in response.text
    assert "Pat Lee" not in response.text


def test_admin_full_list_search_and_event_filter(client):
    response = client.post("/admin/login", data={"email": "owner@example.test", "password": "test-admin-password"}, follow_redirects=False)
    assert response.status_code == 303
    response = client.get("/admin")
    assert response.status_code == 200
    assert "Pat Lee" in response.text
    assert "Jo Tan" in response.text
    assert "Value" in response.text
    assert "Designer Name" in response.text
    assert "Robin Ash" in response.text
    assert "$60" in response.text
    assert "Last updated 25 Nov 2026, 4:47 pm SGT" in response.text

    by_event = client.get("/admin?event=RF2 (2 Feb 2026)")
    assert "Jo Tan" in by_event.text
    assert "Pat Lee" not in by_event.text

    by_query = client.get("/admin?q=oak")
    assert "Oak voucher" in by_query.text
    assert "60 grab" not in by_query.text


def test_staff_lookup_returns_only_matching_rows(client):
    sign_in(client)
    response = client.post("/lookup", data={"phone": "+65 1111 2222"}, follow_redirects=True)
    assert response.status_code == 200
    assert "Oak voucher" in response.text
    assert "Pat Lee" in response.text
    for secret in OTHER:
        assert secret not in response.text


def test_number_normalisation(client):
    sign_in(client)
    for typed in ("1111 2222", "1111-2222", "+65 1111 2222", "65 11112222"):
        lookup_reset = client
        response = lookup_reset.post("/lookup", data={"phone": typed}, follow_redirects=True)
        assert response.status_code == 200
        assert "Oak voucher" in response.text
        assert "Jo Tan" not in response.text


def test_no_match_message(client):
    sign_in(client)
    response = client.post("/lookup", data={"phone": "12121212"}, follow_redirects=True)
    assert "No lucky draw records found for this designer number." in response.text
    assert "Pat Lee" not in response.text
    assert "Jo Tan" not in response.text


def test_invalid_number_stays_on_the_form(client):
    sign_in(client)
    response = client.post("/lookup", data={"phone": "1234"}, follow_redirects=False)
    assert response.status_code == 400
    assert "8-digit" in response.text
    assert "No lucky draw records found for this designer number." not in response.text


def test_change_number_clears_the_lookup(client):
    sign_in(client)
    client.post("/lookup", data={"phone": "33334444"}, follow_redirects=True)
    cleared = client.post("/lookup/clear", follow_redirects=False)
    assert cleared.status_code == 303
    again = client.get("/results", follow_redirects=False)
    assert again.status_code == 303
    assert again.headers["location"] == "/"


def test_search_on_results_stays_inside_the_matched_rows(client):
    sign_in(client)
    client.post("/lookup", data={"phone": "11112222"}, follow_redirects=True)
    narrowed = client.get("/results?q=voucher")
    assert "Oak voucher" in narrowed.text
    assert "60 grab" not in narrowed.text
    missed = client.get("/results?q=brass")
    assert "No matching wins in this list." in missed.text
    assert "60 grab" not in missed.text


def test_rate_limit_uses_rightmost_forwarded_for(client):
    sign_in(client)
    for index in range(10):
        response = client.post(
            "/lookup",
            data={"phone": "12121212"},
            headers={"X-Forwarded-For": f"1.2.3.{index}, 10.2.2.2"},
            follow_redirects=False,
        )
        assert response.status_code == 303
    blocked = client.post(
        "/lookup",
        data={"phone": "12121212"},
        headers={"X-Forwarded-For": "1.2.3.4, 10.2.2.2"},
        follow_redirects=False,
    )
    assert blocked.status_code == 429
    assert "Too many lookups" in blocked.text
    assert "Pat Lee" not in blocked.text
    other = client.post(
        "/lookup",
        data={"phone": "11112222"},
        headers={"X-Forwarded-For": "10.2.2.2, 10.4.4.4"},
        follow_redirects=True,
    )
    assert other.status_code == 200
    assert "Oak voucher" in other.text
    assert "Jo Tan" not in other.text


def test_refresh_keeps_last_good_rows(client, monkeypatch):
    def boom():
        raise RuntimeError("supabase down")

    monkeypatch.setattr("app.store.load_all", boom)
    client.post("/admin/login", data={"email": "owner@example.test", "password": "test-admin-password"})
    response = client.post("/admin/refresh", follow_redirects=False)
    assert response.status_code == 303
    from app.store import store
    import time

    for _ in range(50):
        if store.last_error == "RuntimeError" and not store.refreshing:
            break
        time.sleep(0.05)
    page = client.get("/admin")
    assert page.status_code == 200
    assert "RuntimeError" in page.text
    assert "Pat Lee" in page.text
    assert "Jo Tan" in page.text


def test_rows_constant_is_used():
    assert len(ROWS) == 2


def test_home_is_never_redirected_to_results(client):
    sign_in(client)
    page = client.get("/", follow_redirects=False)
    assert page.status_code == 200
    assert "Enter an 8-digit" in page.text or "8-digit number" in page.text or 'name="phone"' in page.text
    assert "Oak voucher" not in page.text
    assert page.headers.get("location") is None


def test_home_shows_blank_form_and_clears_lookup_cookie(client):
    sign_in(client)
    started = client.post("/lookup", data={"phone": "11112222"}, follow_redirects=False)
    assert started.status_code == 303
    assert started.headers["location"] == "/results"
    assert "ldh_phone" in started.cookies or "ldh_phone" in client.cookies

    results = client.get("/results", follow_redirects=False)
    assert results.status_code == 200
    assert "Oak voucher" in results.text

    home = client.get("/", follow_redirects=False)
    assert home.status_code == 200
    assert "Oak voucher" not in home.text
    assert 'name="phone"' in home.text
    # Cookie is cleared so a later restore of /results also goes back to the form.
    leftover = client.cookies.get("ldh_phone")
    assert leftover in (None, "")
    again = client.get("/results", follow_redirects=False)
    assert again.status_code == 303
    assert again.headers["location"] == "/"
