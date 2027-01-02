import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

os.environ["ADMIN_OWNER_EMAILS"] = "owner@example.test"
os.environ["SESSION_SECRET"] = "test-session-secret-value"
os.environ.pop("ADMIN_PASSWORD", None)
os.environ.pop("ADMIN_PASSWORD_LOGIN", None)
os.environ.pop("APP_PASSWORD", None)
os.environ["SKIP_STARTUP_REFRESH"] = "1"
os.environ.pop("SUPABASE_URL", None)
os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)
os.environ.pop("DATA_KEY", None)
os.environ.pop("VIEWER_PASSWORD", None)
os.environ.pop("TRUST_CF_CONNECTING_IP", None)
os.environ.pop("PRE_RENOCODE_CSV_ENC", None)
os.environ.pop("DESIGNER_CONSTANTS_ENC", None)
os.environ.pop("GOOGLE_SHEETS_ID", None)
os.environ.pop("GOOGLE_SERVICE_ACCOUNT_EMAIL", None)
os.environ.pop("GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY", None)
os.environ.pop("CLAIM_LINK_SECRET", None)
os.environ.pop("CLAIM_BASE_URL", None)
os.environ.pop("CLAIM_NOTIFY_TO", None)
os.environ.pop("CLAIM_DEV_FIXTURE", None)
os.environ.pop("CLAIM_UPLOAD_DIR", None)
os.environ.pop("SMTP_HOST", None)
os.environ.pop("SMTP_PORT", None)
os.environ.pop("SMTP_USER", None)
os.environ.pop("SMTP_PASS", None)
os.environ.pop("EMAIL_FROM", None)
os.environ.pop("R2_ACCOUNT_ID", None)
os.environ.pop("R2_ACCESS_KEY_ID", None)
os.environ.pop("R2_SECRET_ACCESS_KEY", None)
os.environ.pop("R2_BUCKET", None)

import pytest
from fastapi.testclient import TestClient

from app.csrf import CSRF_COOKIE, CSRF_FIELD
from app.main import app
from app.activity import reset_activity_queue
from app.admin_store import reset_admin_cache
from app.claim_mail import reset_mailer
from app.admin_store import seed_owners, set_password
from app.claim_sheet import MemoryClaimBackend, reset_claim_backend, reset_claim_cache, set_claim_backend
from app.claim_storage import reset_proof_store
from app.sheets import reset_token_cache
from app.ratelimit import (
    claim_ip_limiter,
    claim_token_limiter,
    login_limiter,
    lookup_limiter,
    note_designer_limiter,
    note_ip_limiter,
    otp_email_limiter,
    otp_ip_limiter,
    otp_phone_limiter,
)
from app.status_import import reset_import_previews
from app.store import store
from app.win_status import reset_status_state

OWNER_EMAIL = "owner@example.test"
OWNER_PASSWORD = "test-admin-password"


def ensure_test_admin() -> None:
    from app.claim_sheet import claims_configured

    if not claims_configured():
        set_claim_backend(MemoryClaimBackend())
    reset_admin_cache()
    seed_owners()
    set_password(OWNER_EMAIL, OWNER_PASSWORD)


ROWS = [
    {
        "event": "RF1 (1 Jan 2026)",
        "id_firm": "North Studio",
        "designer_name": "Robin Ash",
        "id_number": "11112222",
        "homeowner": "Pat Lee",
        "homeowner_number": "33334444",
        "item_won": "Oak voucher",
        "prize_value": "",
        "win_id": "pre:p1",
    },
    {
        "event": "RF2 (2 Feb 2026)",
        "id_firm": "South Studio",
        "designer_name": "Kai Moss",
        "id_number": "55556666",
        "homeowner": "Jo Tan",
        "homeowner_number": "77778888",
        "item_won": "60 grab",
        "prize_value": "$60",
        "win_id": "pre:p2",
    },
]


def _ensure_csrf(test_client: TestClient) -> str:
    token = test_client.cookies.get(CSRF_COOKIE)
    if token:
        return token
    test_client.get("/login")
    return test_client.cookies.get(CSRF_COOKIE) or ""


def attach_csrf(test_client: TestClient) -> TestClient:
    original_post = test_client.post

    def post(url, *args, **kwargs):
        skip_csrf = kwargs.pop("skip_csrf", False)
        if not skip_csrf:
            data = kwargs.get("data")
            files = kwargs.get("files")
            json_body = kwargs.get("json")
            content = kwargs.get("content")
            if data is None and files is None and json_body is None and content is None:
                data = {}
            if files is not None and data is None:
                data = {}
            if isinstance(data, dict) and CSRF_FIELD not in data:
                data = dict(data)
                data[CSRF_FIELD] = _ensure_csrf(test_client)
                kwargs["data"] = data
        return original_post(url, *args, **kwargs)

    test_client.post = post  # type: ignore[method-assign]
    test_client.raw_post = original_post  # type: ignore[attr-defined]
    return test_client


def _wait_for_refresh() -> None:
    deadline = time.time() + 2
    while store.refreshing and time.time() < deadline:
        time.sleep(0.01)


@pytest.fixture
def client():
    _wait_for_refresh()
    store.set_rows(ROWS, updated_at=datetime(2026, 11, 25, 16, 47, tzinfo=ZoneInfo("Asia/Singapore")))
    lookup_limiter.reset()
    login_limiter.reset()
    claim_ip_limiter.reset()
    claim_token_limiter.reset()
    otp_ip_limiter.reset()
    otp_email_limiter.reset()
    otp_phone_limiter.reset()
    note_ip_limiter.reset()
    note_designer_limiter.reset()
    reset_claim_backend()
    reset_claim_cache()
    reset_admin_cache()
    reset_activity_queue()
    reset_proof_store()
    reset_mailer()
    reset_token_cache()
    reset_status_state()
    reset_import_previews()
    ensure_test_admin()
    with TestClient(app) as test_client:
        yield attach_csrf(test_client)
    _wait_for_refresh()
    reset_claim_backend()
    reset_claim_cache()
    reset_admin_cache()
    reset_activity_queue()
    reset_proof_store()
    reset_mailer()
    reset_token_cache()
    reset_status_state()
    reset_import_previews()
