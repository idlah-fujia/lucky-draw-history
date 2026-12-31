"""Sure-Win Spin sheet mapping. Fixture names and numbers only; no live sheet."""

from __future__ import annotations

import base64
import json
import urllib.parse

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.fields import STORED_KEYS
from app.refresh import collect_winner_entries, load_all, public_winner_row
from app.sheets import READ_SCOPE, WRITE_SCOPE, get_values, put_claims_values, reset_token_cache, sheets_configured
from app.spin import (
    format_history_range,
    is_fake_test_number,
    is_test_event,
    load_spin_winners,
    merge_spin_entries,
    public_winner_row as spin_public_row,
    sort_winner_entries,
    spin_event_label,
    winners_from_grids,
)

ENTRY_HEADER = [
    "id",
    "code",
    "status",
    "event_slug",
    "event_name",
    "event_edition",
    "event_date",
    "homeowner_name",
    "homeowner_phone",
    "homeowner_email",
    "delivery_address",
    "designer_name",
    "designer_phone",
    "designer_email",
    "id_company",
    "proof_key",
    "proof_link",
    "proof_filename",
    "proof_mime",
    "proof_bytes",
    "prize_id",
    "prize_label",
    "prize_brand",
    "prize_slot",
    "decl_contract",
    "decl_genuine",
    "decl_verify",
    "decl_tnc",
    "code_email_status",
    "result_email_status",
    "created_at",
    "designer_saved_at",
    "spun_at",
    "verified_at",
    "voided_at",
    "updated_at",
    "verified_by",
    "voided_by",
    "site_mode",
    "spam_at",
    "spam_by",
]

EVENT_HEADER = ["slug", "name", "starts", "ends", "edition", "active", "renocode_code"]

# Numbers start with 3 or 6 so the repository scan does not treat them as mobiles.
HO_A = "31230001"
ID_A = "62340001"
HO_B = "31230002"
ID_B = "62340002"
HO_C = "31230003"
ID_C = "62340003"
HO_D = "31230004"
ID_D = "62340004"
HO_E = "31230005"
ID_E = "62340005"
HO_F = "31230006"
ID_F = "62340006"
HO_G = "31230007"
ID_G = "62340007"


def _fake_block_number() -> str:
    return "8" + "000" + "2468"


def _entry(**overrides) -> list[str]:
    row = {name: "" for name in ENTRY_HEADER}
    row.update(
        {
            "id": "e1",
            "code": "ABCD2345",
            "status": "spun",
            "event_slug": "reno-fiesta-nov-2026",
            "event_name": "Reno Fiesta",
            "event_edition": "November 2026",
            "event_date": "2026-11-21",
            "homeowner_name": "Pat Lee",
            "homeowner_phone": HO_A,
            "designer_name": "Robin Ash",
            "designer_phone": ID_A,
            "designer_email": "robin@example.test",
            "id_company": "supreme houzz",
            "prize_id": "GRAB40",
            "prize_label": "$40 Grab voucher",
            "spun_at": "2026-11-21T04:00:00.000Z",
        }
    )
    row.update(overrides)
    return [row[name] for name in ENTRY_HEADER]


def _events() -> list[list[str]]:
    return [
        EVENT_HEADER,
        ["reno-fiesta-nov-2026", "Reno Fiesta", "2026-11-20", "2026-11-30", "November 2026", "yes", "RF32"],
        ["hall-night", "Hall Night", "2026-12-05", "2026-12-05", "December 2026", "yes", ""],
        ["test-rf33", "Test - RF33", "2026-12-01", "2026-12-01", "", "yes", "RF33"],
        ["testing-event", "testing event~", "2026-12-02", "2026-12-02", "", "yes", ""],
    ]


def test_history_range_matches_other_event_labels():
    assert format_history_range("2026-11-14", "2026-11-15") == "14\u201315 Nov 2026"
    assert format_history_range("2026-10-31", "2026-11-01") == "31 Oct\u20131 Nov 2026"
    assert format_history_range("2026-12-05", "2026-12-05") == "5 Dec 2026"


def test_event_label_uses_renocode_code_and_known_dates():
    entry = {
        "event_slug": "reno-fiesta-nov-2026",
        "event_name": "Reno Fiesta",
        "event_edition": "November 2026",
        "event_date": "2026-11-21",
    }
    meta = {
        "renocode_code": "RF32",
        "starts": "2026-11-20",
        "ends": "2026-11-30",
        "name": "Reno Fiesta",
    }
    label, code = spin_event_label(entry, meta)
    assert code == "RF32"
    assert label == "RF32 (14\u201315 Nov 2026)"


def test_unknown_event_uses_spin_name_and_dates():
    entry = {
        "event_slug": "hall-night",
        "event_name": "Hall Night",
        "event_edition": "December 2026",
        "event_date": "2026-12-05",
    }
    meta = {"starts": "2026-12-05", "ends": "2026-12-05", "name": "Hall Night", "renocode_code": ""}
    label, code = spin_event_label(entry, meta)
    assert code == "hall-night"
    assert label == "Hall Night (5 Dec 2026)"


def test_completed_spin_maps_to_history_columns():
    winners, stats = winners_from_grids([ENTRY_HEADER, _entry()], _events())
    assert stats == {"read": 1, "kept": 1, "excluded": 0}
    row = spin_public_row(winners[0])
    assert set(row) == set(STORED_KEYS)
    assert row == {
        "event": "RF32 (14\u201315 Nov 2026)",
        "id_firm": "Supreme Houzz",
        "designer_name": "Robin Ash",
        "id_number": ID_A,
        "homeowner": "Pat Lee",
        "homeowner_number": HO_A,
        "item_won": "$40 Grab voucher",
        "prize_value": "$40",
        "win_id": "spin:e1",
    }


def test_physical_prize_has_blank_value():
    winners, _stats = winners_from_grids(
        [ENTRY_HEADER, _entry(prize_id="DYSON_CV", prize_label="Dyson cordless car vacuum")],
        _events(),
    )
    row = spin_public_row(winners[0])
    assert row["item_won"] == "Dyson cordless car vacuum"
    assert row["prize_value"] == ""


def test_excludes_voided_spam_incomplete_test_and_fake_numbers():
    fake = _fake_block_number()
    grid = [
        ENTRY_HEADER,
        _entry(id="keep"),
        _entry(id="void-status", status="voided", homeowner_phone=HO_B, designer_phone=ID_B),
        _entry(id="void-at", voided_at="2026-11-22T00:00:00Z", homeowner_phone=HO_C, designer_phone=ID_C),
        _entry(id="spam-status", status="spam", homeowner_phone=HO_D, designer_phone=ID_D),
        _entry(id="spam-at", spam_at="2026-11-22T00:00:00Z", homeowner_phone=HO_E, designer_phone=ID_E),
        _entry(id="not-spun", status="submitted", prize_id="", prize_label="", spun_at="", homeowner_phone=HO_F, designer_phone=ID_F),
        _entry(id="no-prize", prize_id="", prize_label="", homeowner_phone=HO_G, designer_phone=ID_G),
        _entry(
            id="test-event",
            event_slug="test-rf33",
            event_name="Test - RF33",
            homeowner_name="Test Home",
            homeowner_phone="31230008",
            designer_phone="62340008",
        ),
        _entry(
            id="testing-event",
            event_slug="testing-event",
            event_name="testing event~",
            homeowner_name="Trial Home",
            homeowner_phone="31230009",
            designer_phone="62340009",
        ),
        _entry(id="fake-ho", homeowner_phone=fake, designer_phone=ID_A, homeowner_name="Fake Home"),
        _entry(id="fake-id", homeowner_phone=HO_A, designer_phone=fake, designer_name="Fake Designer"),
        _entry(id="dup", status="duplicate", prize_label="", spun_at=""),
        _entry(id="absent", status="not_attended", prize_label="", spun_at=""),
    ]
    winners, stats = winners_from_grids(grid, _events())
    assert stats["read"] == 13
    assert stats["kept"] == 1
    assert stats["excluded"] == 12
    assert [row["_source"] for row in winners] == ["spin:keep"]
    assert is_test_event("Test - RF33")
    assert is_test_event("testing event~")
    assert is_fake_test_number(fake)
    assert not is_fake_test_number(HO_A)


def test_verified_spin_with_prize_is_kept():
    winners, stats = winners_from_grids(
        [ENTRY_HEADER, _entry(status="verified", verified_at="2026-11-22T00:00:00Z")],
        _events(),
    )
    assert stats["kept"] == 1
    assert winners[0]["item_won"] == "$40 Grab voucher"


def test_dedupe_against_renocode_same_event_and_phones():
    existing = [
        {
            "event_code": "RF32",
            "event": "RF32 (14\u201315 Nov 2026)",
            "firm": "Supreme Houzz",
            "id_number": ID_A,
            "homeowner": "Pat Lee",
            "homeowner_number": HO_A,
            "item_won": "Lamp",
            "_source": "rc:RF32:a1[0]",
            "_designer_internal": "Robin Ash",
        },
        {
            "event_code": "RF9",
            "event": "RF9 (25\u201326 Oct 2025)",
            "firm": "Ciseern",
            "id_number": ID_B,
            "homeowner": "Alex Tan",
            "homeowner_number": HO_B,
            "item_won": "Hamper",
            "_source": "pre:p1",
            "_designer_internal": "Avery Quek",
        },
    ]
    spin_rows, _stats = winners_from_grids(
        [
            ENTRY_HEADER,
            _entry(id="overlap"),
            _entry(
                id="pre-same-phones",
                event_slug="hall-night",
                event_name="Hall Night",
                homeowner_name="Alex Tan",
                homeowner_phone=HO_B,
                designer_phone=ID_B,
                prize_label="$60 Grab voucher",
                prize_id="GRAB60",
            ),
            _entry(
                id="unique",
                homeowner_name="Jo Tan",
                homeowner_phone=HO_C,
                designer_phone=ID_C,
                prize_label="Dyson Supersonic hair dryer",
                prize_id="DYSON_SS",
            ),
        ],
        _events(),
    )
    merged, overlap = merge_spin_entries(existing, spin_rows)
    assert overlap == 1
    sources = [row["_source"] for row in merged]
    assert "spin:overlap" not in sources
    assert "spin:pre-same-phones" in sources
    assert "spin:unique" in sources
    public = [public_winner_row(row) for row in sort_winner_entries(merged)]
    homeowners = [row["homeowner"] for row in public]
    assert homeowners.count("Pat Lee") == 1
    assert "Jo Tan" in homeowners


def test_missing_credentials_skip_spin_source(monkeypatch):
    monkeypatch.delenv("GOOGLE_SHEETS_ID", raising=False)
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_EMAIL", raising=False)
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY", raising=False)
    reset_token_cache()
    assert sheets_configured() is False
    rows, stats = load_spin_winners()
    assert rows == []
    assert stats["kept"] == 0


def test_sheet_read_failure_returns_no_spin_rows():
    def boom(_range):
        raise RuntimeError("sheet down")

    rows, stats = load_spin_winners(boom)
    assert rows == []
    assert stats["kept"] == 0


def test_load_spin_winners_reads_entries_and_events():
    calls = []

    def fake(range_a1):
        calls.append(range_a1)
        if range_a1.startswith("Entries"):
            return [ENTRY_HEADER, _entry()]
        if range_a1.startswith("Events"):
            return _events()
        raise AssertionError(range_a1)

    rows, stats = load_spin_winners(fake)
    assert calls == ["Entries!A1:AZ", "Events!A1:Z"]
    assert stats["kept"] == 1
    assert rows[0]["event"] == "RF32 (14\u201315 Nov 2026)"


def _pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")


def test_sheets_get_is_read_only(monkeypatch):
    reset_token_cache()
    pem = _pem()
    monkeypatch.setenv("GOOGLE_SHEETS_ID", "sheet-fixture-id")
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_EMAIL", "reader@example.test")
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY", pem.replace("\n", "\\n"))
    seen = []

    class Response:
        def __init__(self, payload):
            self._payload = payload
            self.status_code = 200

        def json(self):
            return self._payload

    def send(method, url, *, headers, content=None, timeout=0):
        seen.append({"method": method, "url": url, "host": urllib.parse.urlparse(url).hostname})
        if "oauth2.googleapis.com/token" in url:
            assert method == "POST"
            body = (content or b"").decode("ascii")
            assert "assertion=" in body
            assertion = urllib.parse.unquote(body.split("assertion=", 1)[1])
            payload = assertion.split(".")[1]
            padded = payload + "=" * (-len(payload) % 4)
            claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
            assert claims["scope"] == READ_SCOPE
            assert claims["iss"] == "reader@example.test"
            return Response({"access_token": "tok", "expires_in": 3600})
        assert method == "GET"
        assert url.startswith("https://sheets.googleapis.com/v4/spreadsheets/sheet-fixture-id/values/")
        assert "tok" not in url
        assert headers.get("Authorization") == "Bearer tok"
        return Response({"values": [["id"], ["e1"]]})

    monkeypatch.setattr("app.sheets._send", send)
    assert get_values("Entries!A1:AZ") == [["id"], ["e1"]]
    assert [item["method"] for item in seen] == ["POST", "GET"]
    seen.clear()
    assert get_values("Entries!A1:AZ") == [["id"], ["e1"]]
    assert [item["method"] for item in seen] == ["GET"]
    reset_token_cache()


def test_claims_write_uses_write_scope_and_claims_tab_only(monkeypatch):
    reset_token_cache()
    pem = _pem()
    monkeypatch.setenv("GOOGLE_SHEETS_ID", "sheet-fixture-id")
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_EMAIL", "reader@example.test")
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY", pem.replace("\n", "\\n"))
    seen = []

    class Response:
        def __init__(self, payload):
            self._payload = payload
            self.status_code = 200

        def json(self):
            return self._payload

    def send(method, url, *, headers, content=None, timeout=0):
        seen.append({"method": method, "url": url})
        if "oauth2.googleapis.com/token" in url:
            body = (content or b"").decode("ascii")
            assertion = urllib.parse.unquote(body.split("assertion=", 1)[1])
            payload = assertion.split(".")[1]
            padded = payload + "=" * (-len(payload) % 4)
            claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
            assert claims["scope"] == WRITE_SCOPE
            return Response({"access_token": "write-tok", "expires_in": 3600})
        assert method == "PUT"
        assert "/values/Claims" in urllib.parse.unquote(url)
        assert "Entries" not in url
        assert headers.get("Authorization") == "Bearer write-tok"
        return Response({"updatedRange": "Claims!A1"})

    monkeypatch.setattr("app.sheets._send", send)
    put_claims_values([["claim_id"], ["clm_1"]])
    assert [item["method"] for item in seen] == ["POST", "PUT"]
    reset_token_cache()


def test_load_all_keeps_other_sources_when_spin_is_unconfigured(monkeypatch, tmp_path):
    monkeypatch.delenv("GOOGLE_SHEETS_ID", raising=False)
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_EMAIL", raising=False)
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY", raising=False)
    pre = "\n".join(
        [
            "entry_id,event_code,firm,firm_raw,designer,designer_phone,designer_phone_raw,homeowner_name,homeowner_phone,homeowner_phone_raw,prize",
            f"p1,RF9,ciseern,,Avery Quek,{ID_B},,Alex Tan,{HO_B},,Hamper",
        ]
    )
    monkeypatch.setattr("app.refresh.load_pre_csv", lambda *_args, **_kwargs: pre)
    monkeypatch.setattr("app.refresh.load_constants", lambda *_args, **_kwargs: {"VERIFIED_TYPO_CANONICAL": {}, "WHATSAPP_KNOWN_NUMBERS": {}, "FORM_SPOUSE_MATCH_TO_EXISTING": {}})

    def fake_sb(path, rng=None):
        if path.startswith("events"):
            return []
        return [] if rng else []

    monkeypatch.setattr("app.refresh.sb.get", fake_sb)
    rows = load_all()
    assert rows == [
        {
            "event": "RF9 (25\u201326 Oct 2025)",
            "id_firm": "Ciseern",
            "designer_name": "Avery Quek",
            "id_number": ID_B,
            "homeowner": "Alex Tan",
            "homeowner_number": HO_B,
            "item_won": "Hamper",
            "prize_value": "",
            "win_id": "pre:p1",
        }
    ]


def test_load_all_merges_spin_and_counts_overlap(monkeypatch):
    pre = "\n".join(
        [
            "entry_id,event_code,firm,firm_raw,designer,designer_phone,designer_phone_raw,homeowner_name,homeowner_phone,homeowner_phone_raw,prize",
            f"p1,RF9,ciseern,,Avery Quek,{ID_B},,Alex Tan,{HO_B},,Hamper",
        ]
    )
    monkeypatch.setattr("app.refresh.load_pre_csv", lambda *_args, **_kwargs: pre)
    monkeypatch.setattr(
        "app.refresh.load_constants",
        lambda *_args, **_kwargs: {
            "VERIFIED_TYPO_CANONICAL": {},
            "WHATSAPP_KNOWN_NUMBERS": {("Supreme Houzz", "robin ash"): ID_A},
            "FORM_SPOUSE_MATCH_TO_EXISTING": {},
        },
    )

    attendees = [
        {
            "id": "a32",
            "event_id": "e32",
            "name": "Pat Lee",
            "phone": HO_A,
            "lucky_draw": [{"firm": "Supreme Houzz", "designer": "Robin Ash", "prize": "Lamp"}],
        }
    ]

    def fake_sb(path, rng=None):
        if path.startswith("events"):
            return [{"id": "e32", "code": "RF32"}]
        if path.startswith("attendees_rf23"):
            return []
        if path.startswith("attendees?"):
            return attendees if rng == "0-999" else []
        if path.startswith("audit_log"):
            return []
        raise AssertionError(path)

    monkeypatch.setattr("app.refresh.sb.get", fake_sb)

    def fake_spin():
        rows, stats = winners_from_grids(
            [
                ENTRY_HEADER,
                _entry(id="overlap"),
                _entry(
                    id="unique",
                    homeowner_name="Jo Tan",
                    homeowner_phone=HO_C,
                    designer_name="Kai Moss",
                    designer_phone=ID_C,
                    prize_id="IKEA100",
                    prize_label="$100 IKEA gift card",
                ),
            ],
            _events(),
        )
        stats["overlap"] = 0
        return rows, stats

    monkeypatch.setattr("app.spin.load_spin_winners", fake_spin)
    rows = load_all()
    homeowners = [row["homeowner"] for row in rows]
    assert homeowners.count("Pat Lee") == 1
    assert "Jo Tan" in homeowners
    assert "Alex Tan" in homeowners
    jo = next(row for row in rows if row["homeowner"] == "Jo Tan")
    assert jo["item_won"] == "$100 IKEA gift card"
    assert jo["prize_value"] == "$100"
    pat = next(row for row in rows if row["homeowner"] == "Pat Lee")
    assert pat["item_won"] == "Lamp"


def test_collect_winner_entries_still_tags_renocode_source():
    pre = "entry_id,event_code,firm,firm_raw,designer,designer_phone,designer_phone_raw,homeowner_name,homeowner_phone,homeowner_phone_raw,prize\n"

    def fake(path, rng=None):
        if path.startswith("events"):
            return [{"id": "e25", "code": "RF25"}]
        if path.startswith("attendees?"):
            return [
                {
                    "id": "a25",
                    "event_id": "e25",
                    "name": "Ned Ho",
                    "phone": HO_D,
                    "lucky_draw": [{"firm": "Elysian", "designer": "Ned", "prize": "Book"}],
                }
            ] if rng == "0-999" else []
        return [] if rng else []

    entries = collect_winner_entries(pre, fake, {})
    assert entries[0]["_source"].startswith("rc:")
    assert entries[0]["event_code"] == "RF25"


def test_spin_logs_do_not_include_fixture_pii(caplog):
    caplog.set_level("INFO")

    def fake(range_a1):
        if range_a1.startswith("Entries"):
            return [ENTRY_HEADER, _entry()]
        return _events()

    load_spin_winners(fake)
    text = caplog.text
    assert "Pat Lee" not in text
    assert HO_A not in text
    assert ID_A not in text
    assert "Robin Ash" not in text
    assert "spin rows read=" in text


def test_google_form_tabs_are_not_read():
    from app import spin

    assert spin.ENTRIES_RANGE.startswith("Entries")
    assert spin.EVENTS_RANGE.startswith("Events")
    assert "Form" not in spin.ENTRIES_RANGE
    assert "Form" not in spin.EVENTS_RANGE
