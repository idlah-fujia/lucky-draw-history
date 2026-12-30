import os
from datetime import datetime
from zoneinfo import ZoneInfo

os.environ["ADMIN_PASSWORD"] = "test-admin-password"
os.environ["SESSION_SECRET"] = "test-session-secret-value"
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

import pytest
from fastapi.testclient import TestClient

from app.csrf import CSRF_COOKIE, CSRF_FIELD
from app.main import app
from app.ratelimit import login_limiter, lookup_limiter
from app.store import store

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
            if isinstance(data, dict) and CSRF_FIELD not in data:
                data = dict(data)
                data[CSRF_FIELD] = _ensure_csrf(test_client)
                kwargs["data"] = data
        return original_post(url, *args, **kwargs)

    test_client.post = post  # type: ignore[method-assign]
    test_client.raw_post = original_post  # type: ignore[attr-defined]
    return test_client


@pytest.fixture
def client():
    store.set_rows(ROWS, updated_at=datetime(2026, 11, 25, 16, 47, tzinfo=ZoneInfo("Asia/Singapore")))
    lookup_limiter.reset()
    login_limiter.reset()
    with TestClient(app) as test_client:
        yield attach_csrf(test_client)
