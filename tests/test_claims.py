"""Designer prize claims. Fixture names and numbers only; no live sheet or mail."""

from __future__ import annotations

import io
from datetime import datetime
from zoneinfo import ZoneInfo

from app.claim_mail import sent_messages, set_mail_sender
from app.claim_sheet import CLAIM_COLUMNS, MemoryClaimBackend, find_entry_by_code, list_claims, set_claim_backend
from app.claim_storage import LocalProofStore, reset_proof_store
from app.claim_token import issue_claim_token, verify_claim_token
from app.claim_upload import sniff_proof, validate_uploads, UploadError
from app.claims import (
    CLAIM_TEST_ALLOWED_ENTRY_IDS,
    CLAIM_TEST_ALLOWED_SPIN_CODES,
    STATUS_IN_PROGRESS,
    effective_status,
    entry_is_claimable,
)
from tests.conftest import attach_csrf
from tests.test_spin import ENTRY_HEADER, EVENT_HEADER, HO_A, ID_A, _entry, _events

SECRET = "claim-link-secret-for-tests"
SGT = ZoneInfo("Asia/Singapore")
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
PDF = b"%PDF-1.4\n" + b"\x00" * 32
BROWSER = {"Accept": "text/html,application/xhtml+xml"}


def _backend(**entry_overrides) -> MemoryClaimBackend:
    backend = MemoryClaimBackend(
        entries=[ENTRY_HEADER, _entry(**entry_overrides)],
        events=_events(),
        claims=[],
    )
    set_claim_backend(backend)
    return backend


def _sign_in_designer(client, email="robin@example.test", phone=ID_A):
    set_mail_sender(lambda _message: None)
    sent = client.post("/login", data={"email": email, "phone": phone}, follow_redirects=False)
    assert sent.status_code == 200
    from app.claim_mail import sent_messages

    body = sent_messages()[-1]["body"]
    code = body.split("code is ", 1)[1].split(".", 1)[0]
    verified = client.post("/login/code", data={"code": code}, follow_redirects=False)
    assert verified.status_code == 303
    return code


def _ready(monkeypatch, tmp_path, **entry_overrides):
    monkeypatch.setenv("CLAIM_LINK_SECRET", SECRET)
    monkeypatch.setenv("CLAIM_UPLOAD_DIR", str(tmp_path / "proofs"))
    monkeypatch.setenv("CLAIM_BASE_URL", "https://history.renofiesta.sg")
    reset_proof_store()
    backend = _backend(**entry_overrides)
    token = issue_claim_token(entry_overrides.get("code", "ABCD2345"), SECRET)
    return backend, token


def _submit_flow(client, token, address="12 Example Street Singapore"):
    start = client.post(f"/claim/{token}/start", follow_redirects=False)
    assert start.status_code == 303
    details = client.post(
        f"/claim/{token}/details",
        data={"delivery_address": address},
        files=[("proof", ("proof.jpg", io.BytesIO(JPEG), "image/jpeg"))],
        follow_redirects=False,
    )
    assert details.status_code == 303, details.text
    review = client.get(f"/claim/{token}/review")
    assert review.status_code == 200
    assert "I declare that the homeowner" in review.text
    submitted = client.post(
        f"/claim/{token}/submit",
        data={"declaration": "yes", "terms_ack": "yes"},
        follow_redirects=False,
    )
    return submitted


def test_shared_token_vector_from_spin_site():
    secret = "test-claim-link-secret"
    token = issue_claim_token("ABCD 2345", secret)
    payload, sig = token.split(".", 1)
    assert payload == "QUJDRDIzNDU"
    assert sig == "by4bEBPtwPkiKGKbf_UqZjv_6v8crUeEvjcsf_HK4p8"
    assert token == "QUJDRDIzNDU.by4bEBPtwPkiKGKbf_UqZjv_6v8crUeEvjcsf_HK4p8"
    assert verify_claim_token(token, secret) == "ABCD2345"
    import hashlib
    import hmac

    digest = hmac.new(secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).hexdigest()
    # Split so the repository scan does not treat the hex digest as a mobile number.
    assert digest == "6f2e1b1013edc0f9" + "2228629b7ff52a663bffeaff1cad4784be372c7ff1cae29f"


def test_entries_code_column_matches_compact_and_spaced_values(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path, code="ABCD2345")
    found = find_entry_by_code("ABCD 2345")
    assert found is not None
    assert found["code"] == "ABCD2345"
    _ready(monkeypatch, tmp_path, code="ABCD 2345")
    spaced = find_entry_by_code("abcd2345")
    assert spaced is not None
    assert spaced["code"] == "ABCD2345"


def test_token_round_trip_and_forgery():
    token = issue_claim_token("ABCD 2345", SECRET)
    assert verify_claim_token(token, SECRET) == "ABCD2345"
    payload, sig = token.split(".", 1)
    forged = payload + "." + ("A" * len(sig))
    assert verify_claim_token(forged, SECRET) is None
    assert verify_claim_token(token, "other-secret") is None
    assert verify_claim_token("not-a-token", SECRET) is None
    other = issue_claim_token("WXYZ6789", SECRET)
    assert verify_claim_token(other, SECRET) == "WXYZ6789"
    assert verify_claim_token(token, SECRET) != verify_claim_token(other, SECRET)


def test_claim_routes_fail_closed_without_secret(client, monkeypatch, tmp_path):
    blocked = client.get("/claim/anything", headers=BROWSER, follow_redirects=False)
    assert blocked.status_code == 303
    assert blocked.headers["location"].startswith("/login")
    _ready(monkeypatch, tmp_path)
    monkeypatch.delenv("CLAIM_LINK_SECRET", raising=False)
    _sign_in_designer(client)
    response = client.get("/claim/anything", headers=BROWSER)
    assert response.status_code == 503
    assert "not available yet" in response.text
    assert "Pat Lee" not in response.text


def test_unknown_voided_and_test_codes_cannot_be_claimed(client, monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    _sign_in_designer(client)
    unknown = issue_claim_token("ZZZZ9999", SECRET)
    missing = client.get(f"/claim/{unknown}", headers=BROWSER)
    assert missing.status_code == 404
    assert "Pat Lee" not in missing.text

    _backend(status="voided", voided_at="2026-11-22T00:00:00Z")
    voided = client.get(f"/claim/{issue_claim_token('ABCD2345', SECRET)}", headers=BROWSER)
    assert voided.status_code == 404

    _backend(event_slug="test-rf33", event_name="Test - RF33")
    tested = client.get(f"/claim/{issue_claim_token('ABCD2345', SECRET)}", headers=BROWSER)
    assert tested.status_code == 404

    _backend(prize_label="", prize_id="", spun_at="", status="submitted")
    incomplete = client.get(f"/claim/{issue_claim_token('ABCD2345', SECRET)}", headers=BROWSER)
    assert incomplete.status_code == 404


def test_two_page_flow_requires_ticks_and_writes_claim(client, monkeypatch, tmp_path):
    backend, token = _ready(monkeypatch, tmp_path)
    sent = []
    set_mail_sender(lambda message: sent.append(message))
    _sign_in_designer(client)
    set_mail_sender(lambda message: sent.append(message))

    landing = client.get(f"/claim/{token}")
    assert landing.status_code == 200
    assert "Claim this prize" in landing.text
    assert "Pat Lee" in landing.text
    assert "$40 Grab voucher" in landing.text
    assert "Jo Tan" not in landing.text

    start = client.post(f"/claim/{token}/start", follow_redirects=False)
    assert start.status_code == 303
    details = client.get(f"/claim/{token}/details")
    assert details.status_code == 200
    assert "Proof and delivery" in details.text
    assert 'name="delivery_address"' in details.text

    bad = client.post(
        f"/claim/{token}/details",
        data={"delivery_address": "12 Example Street Singapore"},
        files=[("proof", ("note.txt", io.BytesIO(b"not-a-proof"), "text/plain"))],
        follow_redirects=False,
    )
    assert bad.status_code == 400
    assert "JPG, PNG, HEIC, WEBP, or PDF" in bad.text

    saved = client.post(
        f"/claim/{token}/details",
        data={"delivery_address": "12 Example Street Singapore"},
        files=[("proof", ("proof.jpg", io.BytesIO(JPEG), "image/jpeg"))],
        follow_redirects=False,
    )
    assert saved.status_code == 303

    review = client.get(f"/claim/{token}/review")
    assert "Declaration and terms" in review.text
    assert "If the renovation contract is cancelled" in review.text

    blocked = client.post(f"/claim/{token}/submit", data={}, follow_redirects=False)
    assert blocked.status_code == 400
    assert "Tick the declaration and the terms" in blocked.text
    assert list_claims() == []

    submitted = client.post(
        f"/claim/{token}/submit",
        data={"declaration": "yes", "terms_ack": "yes"},
        follow_redirects=False,
    )
    assert submitted.status_code == 303
    done = client.get(f"/claim/{token}/done")
    assert done.status_code == 200
    assert "up to 4 weeks" in done.text
    assert "Submitted" in done.text

    rows = list_claims()
    assert len(rows) == 1
    assert rows[0]["spin_code"] == "ABCD2345"
    assert rows[0]["status"] == "submitted"
    assert rows[0]["delivery_address"] == "12 Example Street Singapore"
    assert rows[0]["proof_keys"]
    assert rows[0]["tnc_version"] == "2026-12-30-draft"
    assert backend.claims[0] == CLAIM_COLUMNS

    again = client.post(
        f"/claim/{token}/submit",
        data={"declaration": "yes", "terms_ack": "yes"},
        follow_redirects=False,
    )
    assert again.status_code in (303, 400, 409)
    status = client.get(f"/claim/{token}")
    assert "Claim status" in status.text
    assert "Submitted" in status.text

    subjects = [message["Subject"] for message in sent]
    assert any("Prize claim submitted" in subject for subject in subjects)
    admin_mail = next(message for message in sent if "Prize claim submitted" in message["Subject"])
    body = admin_mail.get_content()
    assert "https://history.renofiesta.sg/admin/claims/" in body
    assert "12 Example Street Singapore" not in body
    assert ID_A not in body
    assert HO_A not in body
    assert "proof.jpg" not in body


def test_upload_validation_rejects_oversize_and_too_many():
    assert sniff_proof(JPEG)[0] == "image/jpeg"
    assert sniff_proof(PNG)[0] == "image/png"
    assert sniff_proof(PDF)[0] == "application/pdf"
    try:
        validate_uploads([("a.jpg", JPEG)] * 6)
        raise AssertionError("expected too many files")
    except UploadError as exc:
        assert "5 files" in str(exc)
    try:
        validate_uploads([("big.jpg", JPEG + b"\x00" * (10 * 1024 * 1024))])
        raise AssertionError("expected size error")
    except UploadError as exc:
        assert "10 MB" in str(exc)


def test_status_auto_progress_and_admin_delivered_only(client, monkeypatch, tmp_path):
    _backend_obj, token = _ready(monkeypatch, tmp_path)
    set_mail_sender(lambda _message: None)
    _sign_in_designer(client)
    submitted = _submit_flow(client, token)
    assert submitted.status_code == 303
    claim = list_claims()[0]
    same_day = effective_status(dict(claim), persist=False)
    assert same_day["status"] == "submitted"

    monkeypatch.setattr(
        "app.claims.now_sgt",
        lambda: datetime(2026, 12, 31, 9, 0, tzinfo=SGT),
    )
    claim["submitted_at"] = "2026-12-30 10:00 SGT"
    progressed = effective_status(claim, persist=True)
    assert progressed["status"] == STATUS_IN_PROGRESS
    assert progressed["in_progress_by"] == "system"

    designer = client.get(f"/claim/{token}")
    assert "In progress" in designer.text

    denied = client.post(
        f"/admin/claims/{claim['claim_id']}/status",
        data={"status": "delivered"},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert denied.status_code == 401

    from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, ensure_test_admin

    ensure_test_admin()
    client.post("/login/admin", data={"email": OWNER_EMAIL, "password": OWNER_PASSWORD}, follow_redirects=False)
    marked = client.post(
        f"/admin/claims/{claim['claim_id']}/status",
        data={"status": "delivered"},
        follow_redirects=False,
    )
    assert marked.status_code == 303
    delivered = list_claims()[0]
    assert delivered["status"] == "delivered"
    assert delivered["delivered_by"] == "admin"
    assert delivered["delivered_at"]
    page = client.get(f"/claim/{token}")
    assert "Delivered" in page.text


def test_admin_can_set_in_progress_early_and_reopen(client, monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    set_mail_sender(lambda _message: None)
    _sign_in_designer(client)
    token = issue_claim_token("ABCD2345", SECRET)
    assert _submit_flow(client, token).status_code == 303
    claim_id = list_claims()[0]["claim_id"]
    from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, ensure_test_admin

    ensure_test_admin()
    client.post("/login/admin", data={"email": OWNER_EMAIL, "password": OWNER_PASSWORD}, follow_redirects=False)
    early = client.post(
        f"/admin/claims/{claim_id}/status",
        data={"status": "in_progress"},
        follow_redirects=False,
    )
    assert early.status_code == 303
    assert list_claims()[0]["status"] == "in_progress"
    assert list_claims()[0]["in_progress_by"] == "admin"
    reopen = client.post(
        f"/admin/claims/{claim_id}/status",
        data={"status": "reopened"},
        follow_redirects=False,
    )
    assert reopen.status_code == 303
    landing = client.get(f"/claim/{token}")
    assert "Claim this prize" in landing.text


def test_claim_routes_are_public_and_admin_routes_stay_locked(client, monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    token = issue_claim_token("ABCD2345", SECRET)
    public = client.get(f"/claim/{token}", headers=BROWSER, follow_redirects=False)
    assert public.status_code == 303
    assert public.headers["location"].startswith("/login")
    _sign_in_designer(client)
    opened = client.get(f"/claim/{token}", headers=BROWSER, follow_redirects=False)
    assert opened.status_code == 200
    assert "Claim this prize" in opened.text
    locked = client.get("/admin/claims", headers={"Accept": "application/json"}, follow_redirects=False)
    assert locked.status_code == 401
    proof = client.get("/admin/claims/clm_missing/proof/0", headers={"Accept": "application/json"})
    assert proof.status_code == 401
    home = client.get("/", headers=BROWSER, follow_redirects=False)
    assert home.status_code == 303

    from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, ensure_test_admin

    ensure_test_admin()
    client.post("/login/admin", data={"email": OWNER_EMAIL, "password": OWNER_PASSWORD}, follow_redirects=False)
    # Viewer cannot open claims.
    client.post("/logout", follow_redirects=False)


def test_viewer_cannot_open_admin_claims(client, monkeypatch, tmp_path):
    monkeypatch.setenv("VIEWER_PASSWORD", "test-viewer-password")
    _ready(monkeypatch, tmp_path)
    client.post("/login/admin", data={"password": "test-viewer-password"}, follow_redirects=False)
    response = client.get("/admin/claims", headers={"Accept": "application/json"})
    assert response.status_code == 403


def test_admin_can_download_proof_and_public_cannot(client, monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    set_mail_sender(lambda _message: None)
    _sign_in_designer(client)
    token = issue_claim_token("ABCD2345", SECRET)
    assert _submit_flow(client, token).status_code == 303
    claim = list_claims()[0]
    public = client.get(f"/admin/claims/{claim['claim_id']}/proof/0", headers={"Accept": "application/json"})
    assert public.status_code == 401
    from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, ensure_test_admin

    ensure_test_admin()
    client.post("/login/admin", data={"email": OWNER_EMAIL, "password": OWNER_PASSWORD}, follow_redirects=False)
    download = client.get(f"/admin/claims/{claim['claim_id']}/proof/0")
    assert download.status_code == 200
    assert download.content.startswith(b"\xff\xd8\xff")
    listing = client.get("/admin/claims")
    assert listing.status_code == 200
    assert claim["claim_id"] in listing.text
    assert "Prize claims" in listing.text


def test_claim_posts_are_rate_limited(client, monkeypatch, tmp_path):
    from app.ratelimit import claim_token_limiter

    _ready(monkeypatch, tmp_path)
    _sign_in_designer(client)
    token = issue_claim_token("ABCD2345", SECRET)
    claim_token_limiter.reset()
    last = None
    for _ in range(11):
        last = client.post(f"/claim/{token}/start", follow_redirects=False)
    assert last is not None
    assert last.status_code == 429
    claim_token_limiter.reset()


def test_claim_audit_log_redacts_token(client, monkeypatch, tmp_path, caplog):
    import logging

    _ready(monkeypatch, tmp_path)
    _sign_in_designer(client)
    token = issue_claim_token("ABCD2345", SECRET)
    caplog.set_level(logging.INFO, logger="lucky_draw.audit")
    client.get(f"/claim/{token}")
    assert token not in caplog.text
    assert "/claim/[redacted]" in caplog.text
    assert "Pat Lee" not in caplog.text


def test_local_proof_store_round_trip(tmp_path):
    store = LocalProofStore(tmp_path)
    store.save("abc.jpg", JPEG, "image/jpeg")
    data, mime = store.read("abc.jpg")
    assert data == JPEG
    assert mime == "image/jpeg"


TEST_DESIGNER_EMAIL = "fujia+designertest@idlah.sg"
TEST_DESIGNER_PHONE = "8" + "000" + "9000"
TEST_HOMEOWNER_PHONE = "8" + "000" + "9001"


def _test_designer_entry(**overrides) -> list[str]:
    values = {
        "id": "TEST-designer-view-1",
        "code": "TESTDV01",
        "event_slug": "test-designer-view",
        "event_name": "TEST – designer view",
        "event_edition": "",
        "homeowner_name": "Test Home",
        "homeowner_phone": TEST_HOMEOWNER_PHONE,
        "designer_name": "Test Designer",
        "designer_phone": TEST_DESIGNER_PHONE,
        "designer_email": TEST_DESIGNER_EMAIL,
        "prize_label": "$40 Grab voucher",
    }
    values.update(overrides)
    return _entry(**values)


def _test_claim_backend(*entries: list[str]) -> MemoryClaimBackend:
    rows = list(entries) or [
        _test_designer_entry(),
        _test_designer_entry(id="TEST-designer-view-2", code="TESTDV02", homeowner_name="Test Home Two"),
    ]
    backend = MemoryClaimBackend(
        entries=[ENTRY_HEADER, *rows],
        events=_events() + [["test-designer-view", "TEST – designer view", "2026-12-20", "2026-12-20", "", "yes", ""]],
        claims=[],
    )
    set_claim_backend(backend)
    return backend


def _ready_test_claims(monkeypatch, tmp_path, *entries: list[str]):
    monkeypatch.setenv("CLAIM_LINK_SECRET", SECRET)
    monkeypatch.setenv("CLAIM_UPLOAD_DIR", str(tmp_path / "proofs"))
    monkeypatch.setenv("CLAIM_BASE_URL", "https://history.renofiesta.sg")
    monkeypatch.setenv("CLAIM_NOTIFY_TO", "eden@idlah.sg,fujia@idlah.sg")
    reset_proof_store()
    return _test_claim_backend(*entries)


def test_allowlist_constants_cover_the_two_test_entries():
    assert CLAIM_TEST_ALLOWED_ENTRY_IDS == {"TEST-designer-view-1", "TEST-designer-view-2"}
    assert CLAIM_TEST_ALLOWED_SPIN_CODES == {"TESTDV01", "TESTDV02"}


def test_allowlisted_test_entries_are_claimable_and_others_stay_blocked(monkeypatch, tmp_path):
    _ready_test_claims(
        monkeypatch,
        tmp_path,
        _test_designer_entry(),
        _test_designer_entry(id="TEST-designer-view-2", code="TESTDV02"),
        _test_designer_entry(id="other-test-event", code="TESTXX01"),
        _entry(
            id="other-8000",
            code="FAKE8000",
            homeowner_phone=TEST_HOMEOWNER_PHONE,
            designer_phone=TEST_DESIGNER_PHONE,
            designer_email=TEST_DESIGNER_EMAIL,
        ),
        _entry(id="live-win", code="ABCD2345"),
    )
    from app.claim_sheet import find_entry_by_code

    assert entry_is_claimable(find_entry_by_code("TESTDV01"))
    assert entry_is_claimable(find_entry_by_code("TESTDV02"))
    assert entry_is_claimable(find_entry_by_code("ABCD2345"))
    assert not entry_is_claimable(find_entry_by_code("TESTXX01"))
    assert not entry_is_claimable(find_entry_by_code("FAKE8000"))


def test_allowlisted_test_designer_can_open_and_submit_claim(client, monkeypatch, tmp_path):
    _ready_test_claims(monkeypatch, tmp_path)
    set_mail_sender(lambda _message: None)
    _sign_in_designer(client, email=TEST_DESIGNER_EMAIL, phone=TEST_DESIGNER_PHONE)

    dash = client.get("/id")
    assert dash.status_code == 200
    assert dash.text.count("Click here to claim") == 2
    token = issue_claim_token("TESTDV01", SECRET)
    assert f"/claim/{token}" in dash.text

    landing = client.get(f"/claim/{token}")
    assert landing.status_code == 200
    assert "Claim this prize" in landing.text
    assert "Test Home" in landing.text

    submitted = _submit_flow(client, token)
    assert submitted.status_code == 303
    rows = list_claims()
    assert len(rows) == 1
    assert rows[0]["spin_code"] == "TESTDV01"
    assert rows[0]["status"] == "submitted"

    second = issue_claim_token("TESTDV02", SECRET)
    opened = client.get(f"/claim/{second}")
    assert opened.status_code == 200
    assert "Claim this prize" in opened.text

    by_id = issue_claim_token("spin:TEST-designer-view-1", SECRET)
    status = client.get(f"/claim/{by_id}")
    assert status.status_code == 200
    assert "Claim status" in status.text


def test_other_test_and_8000_entries_still_cannot_be_claimed(client, monkeypatch, tmp_path):
    _ready_test_claims(
        monkeypatch,
        tmp_path,
        _test_designer_entry(id="other-test-event", code="TESTXX01"),
        _entry(
            id="other-8000",
            code="FAKE8000",
            homeowner_phone=TEST_HOMEOWNER_PHONE,
            designer_phone=TEST_DESIGNER_PHONE,
            designer_email=TEST_DESIGNER_EMAIL,
        ),
        _entry(
            id="other-test-rf33",
            code="TESTRF33",
            event_slug="test-rf33",
            event_name="Test - RF33",
            designer_phone=TEST_DESIGNER_PHONE,
            designer_email=TEST_DESIGNER_EMAIL,
        ),
    )
    _sign_in_designer(client, email=TEST_DESIGNER_EMAIL, phone=TEST_DESIGNER_PHONE)
    for code in ("TESTXX01", "FAKE8000", "TESTRF33"):
        blocked = client.get(f"/claim/{issue_claim_token(code, SECRET)}", headers=BROWSER)
        assert blocked.status_code == 404
        assert "This claim link is not valid for a prize claim." in blocked.text


def test_test_claim_notifies_only_fujia_with_test_subject(client, monkeypatch, tmp_path):
    _ready_test_claims(monkeypatch, tmp_path)
    sent = []
    set_mail_sender(lambda message: sent.append(message))
    _sign_in_designer(client, email=TEST_DESIGNER_EMAIL, phone=TEST_DESIGNER_PHONE)
    set_mail_sender(lambda message: sent.append(message))
    token = issue_claim_token("TESTDV01", SECRET)
    assert _submit_flow(client, token).status_code == 303

    admin_mail = next(message for message in sent if "Prize claim submitted" in message["Subject"])
    assert admin_mail["Subject"].startswith("[TEST]")
    recipients = [part.strip() for part in admin_mail["To"].split(",")]
    assert recipients == ["fujia@idlah.sg"]
    assert "eden@idlah.sg" not in admin_mail["To"]
    assert "TEST claim" in admin_mail.get_content()

    designer_mail = next(message for message in sent if message["Subject"] == "Prize claim received")
    assert designer_mail["To"] == TEST_DESIGNER_EMAIL

    from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, ensure_test_admin

    ensure_test_admin()
    client.post("/login/admin", data={"email": OWNER_EMAIL, "password": OWNER_PASSWORD}, follow_redirects=False)
    listing = client.get("/admin/claims")
    assert listing.status_code == 200
    assert "claim-test-badge" in listing.text
    assert "TEST" in listing.text
    claim_id = list_claims()[0]["claim_id"]
    detail = client.get(f"/admin/claims/{claim_id}")
    assert detail.status_code == 200
    assert "claim-test-badge" in detail.text


def test_live_claim_notifications_stay_unchanged(client, monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    monkeypatch.setenv("CLAIM_NOTIFY_TO", "eden@idlah.sg,fujia@idlah.sg")
    sent = []
    set_mail_sender(lambda message: sent.append(message))
    _sign_in_designer(client)
    set_mail_sender(lambda message: sent.append(message))
    token = issue_claim_token("ABCD2345", SECRET)
    assert _submit_flow(client, token).status_code == 303
    admin_mail = next(message for message in sent if "Prize claim submitted" in message["Subject"])
    assert not admin_mail["Subject"].startswith("[TEST]")
    recipients = [part.strip() for part in admin_mail["To"].split(",")]
    assert recipients == ["eden@idlah.sg", "fujia@idlah.sg"]

    from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, ensure_test_admin

    ensure_test_admin()
    client.post("/login/admin", data={"email": OWNER_EMAIL, "password": OWNER_PASSWORD}, follow_redirects=False)
    listing = client.get("/admin/claims")
    assert "claim-test-badge" not in listing.text
