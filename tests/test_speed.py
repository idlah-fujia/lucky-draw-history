"""Caches, Monday snapshot schedule, pagination, and activity batching."""

from __future__ import annotations

import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from app.activity import flush_activity, log_activity, pending_activity_rows, reset_activity_queue, stop_activity_worker
from app.admin_store import add_admin, find_admin, list_admins, set_admin_active, set_password
from app.claim_sheet import MemoryClaimBackend, list_claims, save_claim, set_claim_backend
from app.store import last_monday_refresh, next_monday_refresh, store
from tests.conftest import ROWS
from tests.test_spin import ENTRY_HEADER, _entry, _events

OWNER = "fujia@idlah.sg"
OWNER_PASSWORD = "owner-password-1"
ADMIN = "eden@idlah.sg"
ADMIN_PASSWORD = "admin-password-1"
SGT = ZoneInfo("Asia/Singapore")
BROWSER = {"Accept": "text/html,application/xhtml+xml"}


class CountingBackend(MemoryClaimBackend):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls: list[str] = []

    def entries_grid(self):
        self.calls.append("entries_grid")
        return super().entries_grid()

    def events_grid(self):
        self.calls.append("events_grid")
        return super().events_grid()

    def claims_grid(self):
        self.calls.append("claims_grid")
        return super().claims_grid()

    def write_claims(self, grid):
        self.calls.append("write_claims")
        return super().write_claims(grid)

    def admins_grid(self):
        self.calls.append("admins_grid")
        return super().admins_grid()

    def write_admins(self, grid):
        self.calls.append("write_admins")
        return super().write_admins(grid)

    def activity_grid(self):
        self.calls.append("activity_grid")
        return super().activity_grid()

    def append_activity_rows(self, rows):
        self.calls.append("append_activity_rows")
        return super().append_activity_rows(rows)

    def status_grid(self):
        self.calls.append("status_grid")
        return super().status_grid()

    def write_status(self, grid):
        self.calls.append("write_status")
        return super().write_status(grid)


def _sheet():
    backend = CountingBackend(entries=[ENTRY_HEADER, _entry()], events=_events(), claims=[])
    set_claim_backend(backend)
    return backend


def _ready(monkeypatch):
    monkeypatch.setenv("ADMIN_OWNER_EMAILS", OWNER)
    monkeypatch.delenv("ADMIN_PASSWORD_LOGIN", raising=False)
    backend = _sheet()
    set_password(OWNER, OWNER_PASSWORD)
    backend.calls.clear()
    return backend


def test_next_monday_refresh_is_1900_singapore():
    thursday = datetime(2026, 12, 31, 12, 56, tzinfo=SGT)
    nxt = next_monday_refresh(thursday)
    assert nxt == datetime(2027, 1, 4, 19, 0, tzinfo=SGT)
    monday_before = datetime(2027, 1, 4, 18, 59, tzinfo=SGT)
    assert next_monday_refresh(monday_before) == datetime(2027, 1, 4, 19, 0, tzinfo=SGT)
    monday_at = datetime(2027, 1, 4, 19, 0, tzinfo=SGT)
    assert next_monday_refresh(monday_at) == datetime(2027, 1, 11, 19, 0, tzinfo=SGT)
    monday_after = datetime(2027, 1, 4, 19, 1, tzinfo=SGT)
    assert last_monday_refresh(monday_after) == datetime(2027, 1, 4, 19, 0, tzinfo=SGT)
    utc_now = datetime(2026, 12, 31, 4, 56, tzinfo=ZoneInfo("UTC"))
    assert next_monday_refresh(utc_now) == datetime(2027, 1, 4, 19, 0, tzinfo=SGT)


def test_admin_cache_invalidates_on_create_disable_and_password(client, monkeypatch):
    backend = _ready(monkeypatch)
    list_admins()
    backend.calls.clear()
    add_admin(email=ADMIN, name="Eden", created_by=OWNER)
    assert find_admin(ADMIN) is not None
    assert "admins_grid" not in backend.calls
    set_password(ADMIN, ADMIN_PASSWORD)
    cached = find_admin(ADMIN)
    assert cached is not None
    assert cached.get("password_version") == "1"
    set_admin_active(ADMIN, False)
    disabled = find_admin(ADMIN)
    assert disabled is not None
    assert disabled.get("active") == "no"
    assert backend.calls.count("admins_grid") == 0


def test_disabled_admin_session_stops_immediately(client, monkeypatch):
    _ready(monkeypatch)
    add_admin(email=ADMIN, name="Eden", created_by=OWNER)
    set_password(ADMIN, ADMIN_PASSWORD)
    admin_login = client.post("/login/admin", data={"email": ADMIN, "password": ADMIN_PASSWORD}, follow_redirects=False)
    assert admin_login.status_code == 303
    cookie = admin_login.cookies.get("ldh_admin")
    assert client.get("/admin").status_code == 200
    client.post("/logout", follow_redirects=False)
    client.post("/login/admin", data={"email": OWNER, "password": OWNER_PASSWORD}, follow_redirects=False)
    disabled = client.post("/admin/accounts/disable", data={"email": ADMIN}, follow_redirects=False)
    assert disabled.status_code == 303
    client.cookies.clear()
    client.cookies.set("ldh_admin", cookie)
    blocked = client.get("/admin", headers={"Accept": "application/json"}, follow_redirects=False)
    assert blocked.status_code == 401
    login_blocked = client.post("/login/admin", data={"email": ADMIN, "password": ADMIN_PASSWORD}, follow_redirects=False)
    assert login_blocked.status_code == 401


def test_password_change_still_invalidates_cached_session(client, monkeypatch):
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


def test_claim_cache_invalidates_after_claim_write(monkeypatch):
    backend = _ready(monkeypatch)
    assert list_claims() == []
    backend.calls.clear()
    assert list_claims() == []
    assert backend.calls.count("claims_grid") == 0
    save_claim(
        {
            "claim_id": "clm_1",
            "spin_code": "ABCD2345",
            "event": "RF32",
            "designer_name": "Robin",
            "designer_phone": "",
            "id_company": "North",
            "homeowner_name": "Pat",
            "prize_label": "Voucher",
            "delivery_address": "12 Example Street",
            "proof_keys": "k1",
            "declaration_ack_at": "now",
            "tnc_ack_at": "now",
            "tnc_version": "1",
            "status": "submitted",
            "submitted_at": "now",
            "in_progress_at": "",
            "in_progress_by": "",
            "delivered_at": "",
            "delivered_by": "",
            "updated_at": "now",
        }
    )
    rows = list_claims()
    assert len(rows) == 1
    assert rows[0]["claim_id"] == "clm_1"


def test_activity_queue_batches_and_retries(monkeypatch, caplog):
    stop_activity_worker()
    reset_activity_queue()
    backend = _ready(monkeypatch)
    batches: list[list[list[str]]] = []

    def capture(rows):
        batches.append([list(row) for row in rows])
        MemoryClaimBackend.append_activity_rows(backend, rows)

    backend.append_activity_rows = capture  # type: ignore[method-assign]
    log_activity(actor_type="admin", actor_email=OWNER, action="admin_login", result="ok")
    log_activity(actor_type="admin", actor_email=OWNER, action="sign_out", result="ok")
    assert len(pending_activity_rows()) == 2
    assert flush_activity() is True
    assert len(batches) == 1
    assert len(batches[0]) == 2
    assert pending_activity_rows() == []

    def boom(_rows):
        from app.sheets import SheetsError

        raise SheetsError("quota", 429)

    backend.append_activity_rows = boom  # type: ignore[method-assign]
    log_activity(actor_type="system", action="refresh", result="ok")
    caplog.set_level(logging.WARNING)
    assert flush_activity() is False
    assert len(pending_activity_rows()) == 1
    assert "status=429" in caplog.text
    assert OWNER_PASSWORD not in caplog.text


def test_admin_table_pagination_preserves_filters(client):
    rows = []
    for index in range(105):
        rows.append(
            {
                "event": "RF1 (1 Jan 2026)" if index < 102 else "RF2 (2 Feb 2026)",
                "id_firm": "North Studio",
                "designer_name": "Robin Ash",
                "id_number": "11112222",
                "homeowner": f"Pat {index:03d}",
                "homeowner_number": "33334444",
                "item_won": "Oak voucher",
                "prize_value": "",
            }
        )
    store.set_rows(rows)
    client.post("/admin/login", data={"email": "owner@example.test", "password": "test-admin-password"}, follow_redirects=False)
    first = client.get("/admin")
    assert first.status_code == 200
    assert "Pat 000" in first.text
    assert "Pat 099" in first.text
    assert "Pat 100" not in first.text
    assert "Page 1 of 2" in first.text
    assert 'href="/admin?page=2"' in first.text
    second = client.get("/admin?page=2")
    assert "Pat 100" in second.text
    assert "Pat 000" not in second.text
    filtered = client.get("/admin?event=RF2 (2 Feb 2026)")
    assert "Pat 102" in filtered.text
    assert "Pat 000" not in filtered.text
    searched = client.get("/admin?q=Pat 104")
    assert "Pat 104" in searched.text
    assert "Pat 000" not in searched.text
    store.set_rows(ROWS)


def test_warm_admin_page_makes_no_sheet_reads(client, monkeypatch):
    backend = _ready(monkeypatch)
    stop_activity_worker()
    client.post("/login/admin", data={"email": OWNER, "password": OWNER_PASSWORD}, follow_redirects=False)
    flush_activity()
    warm = client.get("/admin")
    assert warm.status_code == 200
    flush_activity()
    backend.calls.clear()
    page = client.get("/admin")
    assert page.status_code == 200
    sheet_reads = [name for name in backend.calls if name.endswith("_grid")]
    assert len(sheet_reads) <= 1
    assert sheet_reads == []


def test_snapshot_refresh_does_not_block_admin_page(client, monkeypatch):
    started = {"go": False}

    def slow():
        started["go"] = True
        time.sleep(0.4)
        return list(ROWS)

    monkeypatch.setattr("app.store.load_all", slow)
    client.post("/admin/login", data={"email": "owner@example.test", "password": "test-admin-password"})
    store.refresh_in_background()
    page = client.get("/admin")
    assert page.status_code == 200
    assert "Pat Lee" in page.text
    deadline = time.time() + 2
    while store.refreshing and time.time() < deadline:
        time.sleep(0.01)
    assert store.refreshing is False
