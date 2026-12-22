import io
import json
import secrets
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from medika.app import create_app
from medika.analysis import decide
from medika.config import Settings
from medika.evidence import ground_extraction, parse_date_quote, parse_days_quote, statement_quote
from medika.identity import IdentityVerifier, issue_assertion
from medika.ocr import IndependentOCR, date_values, evidence_crop, name_value
from medika.documents import PreparedDocument, DocumentReader, inspect_document, _quality_signals
from medika.provider import ProviderError
from test_baseline import result, FakeProvider, FakeReader, upload_and_wait, png_with_qr
from test_reliability import FakeDetector


def raster():
    image = Image.new("RGB", (600, 400), "white")
    draw = ImageDraw.Draw(image)
    for x in range(10, 590, 8):
        draw.line((x, 0, x, 399), fill="black", width=1)
    stream = io.BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


class Engine:
    def __init__(self, name="Nama: Pasien Contoh", confidence=.99):
        self.name, self.confidence = name, confidence

    def __call__(self, image):
        texts = [self.name, "Tgl. Surat:20November2026", "Mulai:20November2026", "Sampai:22November2026"]
        return [([[20, 30+i*70], [400, 30+i*70], [400, 60+i*70], [20, 60+i*70]], text, self.confidence)
                for i, text in enumerate(texts)], []


@pytest.mark.parametrize("text", ["20November2026", "20 November 2026", "20 / 11 / 2026", "2026 - 11 - 20", "20 Nov 2026", "November 20, 2026"])
def test_compact_or_spaced_dates_are_parsed_without_changing_digits(text):
    assert parse_date_quote(text).isoformat() == "2026-11-20"
    assert "2026-11-20" in date_values("Depok," + text)


@pytest.mark.parametrize("text,expected", [
    ("14 August 2025", "2025-08-14"),
    ("August 17, 2025", "2025-08-17"),
    ("14 Aug 2025", "2025-08-14"),
    ("14 October 2025", "2025-10-14"),
    ("14 December 2025", "2025-12-14"),
])
def test_english_month_dates_and_days_are_parsed(text, expected):
    assert parse_date_quote(text).isoformat() == expected
    assert expected in date_values(text)
    assert parse_days_quote("3 (three) days") == 3
    assert parse_days_quote("three days") == 3


def test_name_matching_does_not_accept_substrings_inside_other_names():
    assert name_value("Ali") != name_value("Nama: Khalid")
    assert name_value("Nama Pasien: Tn. Pasien Contoh Umur: 20") == name_value("Pasien Contoh")


def test_statement_separator_tolerance_returns_the_literal_printed_span():
    printed = "Pasien dalam keadaan sakit; sehingga perlu beristirahat selama 1 (satu) hari."
    quote = "dalam keadaan sakit, sehingga perlu beristirahat selama 1 satu hari"
    recovered = statement_quote(quote, printed)
    assert recovered and recovered in printed
    raw = result()
    raw["transcribed_text"] += "\n" + printed
    raw["sick_statement"] = quote
    clean, evidence, _ = ground_extraction(raw)
    assert clean["sick_statement"] == recovered
    assert evidence["sick_statement"]["quote"] in printed


def test_statement_separator_tolerance_keeps_words_negation_and_numbers():
    assert statement_quote("Pasien sakit", "Pasien tidak sakit") is None
    assert statement_quote("istirahat 1 hari", "istirahat 2 hari") is None
    assert statement_quote("memerlukan istirahat", "tidak memerlukan istirahat") is None
    assert statement_quote("Pasien tidak sakit", "Pasien tidak sakit") is None
    assert statement_quote("tidak sakit", "sakit") is None
    assert statement_quote("Pasien tidak dapat bekerja karena sakit", "Pasien tidak dapat bekerja karena sakit")


def check_ocr(engine):
    prepared = PreparedDocument(["original pixels"], "test", {}, 0, source_data=raster())
    fields, provenance, _ = ground_extraction(result())
    return IndependentOCR(Settings(), engine=engine).crosscheck(prepared, fields, provenance, [1])


def test_ocr_agreement_produces_bounded_locations_and_readable_regions():
    checked = check_ocr(Engine())
    assert checked["blocking_fields"] == [] and checked["failed_fields"] == []
    field = checked["fields"]["patient_name"]
    assert field["status"] == "supported" and field["page"] == 1
    assert all(0 <= value <= 1 for value in field["bbox"])
    crop = evidence_crop(raster(), field)
    with Image.open(io.BytesIO(crop)) as image:
        assert 0 < image.width < 600 and 0 < image.height < 400


def test_strong_ocr_disagreement_blocks_without_accusing_forgery():
    checked = check_ocr(Engine("Nama: Pasien Berbeda"))
    assert checked["blocking_fields"] == ["patient_name"]
    decision = decide(result(), {"independent_ocr": checked})
    assert decision["passed"] is False
    assert "independent_ocr" in decision["failed_hard_gates"]
    assert "nama pasien" in " ".join(decision["reasons"])
    assert "surat palsu" not in " ".join(decision["reasons"])


def test_ocr_absence_alone_does_not_reject_a_supported_document():
    checked = check_ocr(Engine(confidence=.5))
    assert len(checked["failed_fields"]) == 4 and checked["blocking_fields"] == []
    assert decide(result(), {"independent_ocr": checked})["passed"] is True


def test_ocr_crash_is_processing_failure_not_document_verdict():
    class Broken:
        def __call__(self, image): raise RuntimeError("synthetic failure")
    with pytest.raises(ProviderError):
        check_ocr(Broken())


def test_image_noise_cannot_hide_extremely_low_exposure():
    import numpy as np
    noise = np.random.default_rng(17).integers(0, 90, size=(600, 400), dtype=np.uint8)
    checked = _quality_signals(Image.fromarray(noise))
    assert checked["sharpness"] > 1.2 and checked["readable"] is False
    assert any("Pencahayaan" in reason for reason in checked["reasons"])


def test_stamp_alone_cannot_be_compensated_by_other_scores():
    raw = result()
    raw.update(has_signature=False, has_qr_code=False, has_stamp=True)
    decision = decide(raw, {"directory_lookup": {
        "facility_status": "matched_live", "lookup_enabled": True,
        "matched_record": {"official_name": "Klinik Contoh Medika", "city": "Tangerang Selatan", "source": "google_places_live"},
        "doctor_lookup_status": "matched_at_facility", "doctor_lookup_enabled": True,
        "doctor_matched_record": {"doctor_name": "dr. Contoh Medika", "facility_name": "Klinik Contoh Medika",
                                  "matched_title": "dr. Contoh Medika - Klinik Contoh Medika", "source": "web_search_live"}}})
    assert decision["score"] >= decision["threshold"]
    assert decision["passed"] is False
    assert "authorization" in decision["failed_hard_gates"]


def test_model_qr_without_readable_payload_cannot_supply_authorization():
    decision = decide(result(has_signature=False, has_qr_code=True, has_stamp=True),
                      {"qr_readable": {"detected": False}})
    assert decision["passed"] is False
    assert "authorization" in decision["failed_hard_gates"]
    assert decision["verification_signals"]["qr_readable"]["accepted_for_authorization"] is False


def test_visible_but_undecodable_qr_cannot_replace_doctor_signature(monkeypatch):
    monkeypatch.setattr("medika.documents._decode_qr_codes", lambda image: [])
    data = png_with_qr("Fictional QR geometry test")
    prepared = DocumentReader().read(data, inspect_document(data, Settings()))
    assert prepared.signals["qr_readable"]["detected"] is False
    assert prepared.signals["qr_decode"]["detected"] is False
    decision = decide(result(has_signature=False, has_qr_code=True, has_stamp=True),
                      {"qr_readable": prepared.signals["qr_readable"]})
    assert decision["passed"] is False


@pytest.mark.parametrize("bbox", [[-1, 0, .8, 1], [0, 0, float("nan"), 1], [.9, 0, .1, 1], [0, 0, 1]])
def test_evidence_crop_rejects_invalid_locations(bbox):
    with pytest.raises(ValueError):
        evidence_crop(raster(), {"page": 1, "bbox": bbox})


def test_pdf_evidence_crop_uses_bounded_page_and_releases_resources():
    fixture = Path(__file__).resolve().parents[1] / "samples/contoh-bukti-pembayaran.pdf"
    crop = evidence_crop(fixture.read_bytes(), {"page": 1, "bbox": [.1, .1, .8, .2]})
    with Image.open(io.BytesIO(crop)) as image:
        assert image.format == "PNG" and 0 < image.width <= 1200 and 0 < image.height <= 400
    with pytest.raises(ValueError):
        evidence_crop(fixture.read_bytes(), {"page": 2, "bbox": [.1, .1, .8, .2]})


def identity_settings(tmp_path):
    return Settings(runtime=tmp_path, identity_mode="signed_proxy", require_token=secrets.token_urlsafe(24),
                    identity_secret=secrets.token_urlsafe(40), independent_ocr_enabled=False)


def headers(settings, user, role="user"):
    return {"Authorization": "Bearer " + settings.require_token, "X-Medika-Request": "dashboard",
            "X-Rehat-Identity": issue_assertion(user, role, settings.identity_secret)}


def test_signed_identity_expiry_signature_and_audience_are_enforced(tmp_path):
    settings = identity_settings(tmp_path)
    verifier = IdentityVerifier(settings)
    signed = issue_assertion("user-a", "user", settings.identity_secret, now=1000)
    assert verifier.resolve(signed, now=1100).role == "user"
    assert verifier.resolve(signed, now=1100).owner_id != "user-a"
    with pytest.raises(ValueError): verifier.resolve(signed + "x", now=1100)
    with pytest.raises(ValueError): verifier.resolve(signed, now=1300)
    with pytest.raises(ValueError): verifier.resolve(signed, now=900)


def test_multiuser_mode_requires_server_secrets_before_creating_storage(tmp_path):
    with pytest.raises(ValueError):
        create_app(Settings(runtime=tmp_path, identity_mode="signed_proxy"))
    assert not (tmp_path / "records").exists()


def test_users_cannot_list_read_review_delete_export_or_crop_other_users_documents(tmp_path):
    settings = identity_settings(tmp_path)
    app = create_app(settings, provider=FakeProvider(), reader=FakeReader(), detector=FakeDetector())
    with TestClient(app) as client:
        client.headers.update(headers(settings, "user-a"))
        run = upload_and_wait(client)
        run_id = run["id"]
        owner = run["owner_id"]
        stored = json.loads(app.state.store._records[run_id]["result"])
        stored["evidence"]["patient_name"]["ocr"] = {"page": 1, "bbox": [.1, .1, .7, .3], "status": "supported"}
        app.state.store.update(run_id, result=json.dumps(stored))
        assert client.get(f"/api/runs/{run_id}/evidence/patient_name").status_code == 200
        client.headers.update(headers(settings, "user-b"))
        assert client.get("/api/runs").json()["runs"] == []
        assert client.get("/api/export").json()["runs"] == []
        for suffix in ["", "/file", "/evidence/patient_name"]:
            assert client.get("/api/runs/" + run_id + suffix).status_code == 404
        assert client.put(f"/api/runs/{run_id}/review", json={"label": "fail"}).status_code == 404
        assert client.delete("/api/runs/" + run_id).status_code == 404
        assert client.post("/api/retention/cleanup", json={"confirm": True}).status_code == 403
        client.headers.update(headers(settings, "administrator", "admin"))
        assert client.get("/api/runs/" + run_id).json()["owner_id"] == owner
        assert len(client.get("/api/export").json()["runs"]) == 1


def test_unsigned_browser_identity_headers_cannot_choose_an_owner(tmp_path):
    settings = identity_settings(tmp_path)
    app = create_app(settings, provider=FakeProvider(), reader=FakeReader(), detector=FakeDetector())
    with TestClient(app) as client:
        response = client.get("/api/runs", headers={"Authorization": "Bearer " + settings.require_token,
                                                    "X-Rehat-User": "administrator"})
        assert response.status_code == 401


def test_retention_requires_server_policy_confirmation_and_never_deletes_active_jobs(tmp_path):
    settings = Settings(runtime=tmp_path, retention_days=7, independent_ocr_enabled=False)
    app = create_app(settings, provider=FakeProvider(), reader=FakeReader(), detector=FakeDetector())
    store = app.state.store
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    recent = datetime.now(timezone.utc).isoformat()
    for run_id, state, created in [("MDK-OLD", "completed", old), ("MDK-ACTIVE", "running", old), ("MDK-NEW", "completed", recent)]:
        (tmp_path / "uploads" / (run_id + ".png")).write_bytes(b"synthetic")
        store.create({"id": run_id, "state": state, "created_at": created, "storage_name": run_id + ".png"})
    with TestClient(app) as client:
        h = {"X-Medika-Request": "dashboard"}
        assert client.get("/api/retention").json()["eligible_records"] == 1
        assert client.post("/api/retention/cleanup", json={}, headers=h).status_code == 422
        assert client.post("/api/retention/cleanup", json={"confirm": True, "days": 0}, headers=h).json()["deleted_records"] == 1
    assert store.get("MDK-OLD") is None
    assert store.get("MDK-ACTIVE") is not None and store.get("MDK-NEW") is not None
    assert not (tmp_path / "uploads/MDK-OLD.png").exists()


def test_retention_is_disabled_without_a_server_policy(tmp_path):
    app = create_app(Settings(runtime=tmp_path, independent_ocr_enabled=False), provider=FakeProvider(), detector=FakeDetector())
    with TestClient(app) as client:
        response = client.post("/api/retention/cleanup", json={"confirm": True}, headers={"X-Medika-Request": "dashboard"})
        assert response.status_code == 409


def test_health_reports_pure_live_directory_quota_without_leaking_api_key(tmp_path):
    secret_key = "google-places-super-secret-api-key-999"
    settings = Settings(
        runtime=tmp_path,
        independent_ocr_enabled=False,
        live_directory=True,
        google_places_api_key=secret_key,
        google_places_monthly_limit=4500,
        google_places_daily_limit=150,
    )
    app = create_app(settings, provider=FakeProvider(), detector=FakeDetector())
    with TestClient(app) as client:
        response = client.get("/api/health")
        assert response.status_code == 200
        body = response.json()
        assert secret_key not in json.dumps(body)
        dir_status = body["directory"]
        assert dir_status["mode"] == "pure_live"
        assert dir_status["scope"] == "indonesia"
        assert dir_status["live_lookup_enabled"] is True
        assert dir_status["providers"] == {
            "google_places": {
                "role": "fallback",
                "configured": True,
                "sku_tier": "text_search_pro",
                "monthly_limit": 4500,
                "monthly_used": 0,
                "monthly_remaining": 4500,
                "daily_limit": 150,
                "daily_used": 0,
                "daily_remaining": 150,
            }
        }
