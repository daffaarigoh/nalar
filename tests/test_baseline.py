import io
import json
import time

import cv2
import pytest
import httpx
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from medika import analyze_sick_letter, check_sick_letter
from medika.analysis import PASS_THRESHOLD, POLICY_VERSION, decide
from medika.app import create_app
from medika.config import Settings
from medika.directory import (
    EntityDirectory,
    GooglePlacesAdapter,
    PlacesQuotaGuard,
    facility_similarity,
)
from medika.documents import DocumentError, DocumentReader, PreparedDocument, inspect_document
from medika.provider import BaselineProvider, ProviderError, parse_json
from medika.store import Store

TEXT = """DATA SINTETIS UNTUK PENGUJIAN
Klinik Contoh Medika
Jl. Sehat No. 10, Tangerang Selatan
No. 012/SKS/XI/2026
Surat Keterangan Sakit
Nama: Pasien Contoh
Pasien memerlukan istirahat selama 3 hari.
Mulai: 2026-11-20
Sampai: 2026-11-22
Tangerang Selatan, 2026-11-20
Dokter: dr. Contoh
SIP: 123/SIP/2026
"""


def result(**overrides):
    data = {
        "document_type": "sick_letter",
        "transcribed_text": TEXT,
        "patient_name": "Pasien Contoh",
        "doctor_name": "dr. Contoh",
        "facility_name": "Klinik Contoh Medika",
        "facility_address": "Jl. Sehat No. 10, Tangerang Selatan",
        "facility_city": "Tangerang Selatan",
        "issue_city": "Tangerang Selatan",
        "stamp_text": "Klinik Contoh Medika",
        "letter_number": "012/SKS/XI/2026",
        "sip_number": "123/SIP/2026",
        "raw_issue_date": "2026-11-20",
        "raw_rest_start": "2026-11-20",
        "raw_rest_end": "2026-11-22",
        "raw_rest_days": "3 hari",
        "issue_date": "2026-11-20",
        "rest_start": "2026-11-20",
        "rest_end": "2026-11-22",
        "rest_days": 3,
        "sick_statement": "Pasien memerlukan istirahat selama 3 hari.",
        "has_signature": True,
        "has_qr_code": False,
        "has_stamp": True,
        "image_quality": "clear",
        "cropped_critical_area": False,
        "uncertainties": [],
        "summary": "Dokumen menyatakan kebutuhan istirahat.",
    }
    data.update(overrides)
    # Fixtures describe actual written evidence. Deliberate contradictions in new
    # regression tests are introduced after constructing this consistent fixture.
    if "transcribed_text" not in overrides:
        for key, prefix in (("issue_date", "Tangerang Selatan, "), ("rest_start", "Mulai: "), ("rest_end", "Sampai: ")):
            if key in overrides:
                original = "2026-11-22" if key == "rest_end" else "2026-11-20"
                value = overrides[key]
                data["raw_" + key] = value
                data["transcribed_text"] = data["transcribed_text"].replace(prefix + original, prefix + (value or ""))
        if "rest_days" in overrides and type(overrides["rest_days"]) is int:
            value = overrides["rest_days"]
            data["raw_rest_days"] = f"{value} hari"
            data["transcribed_text"] = data["transcribed_text"].replace("3 hari", f"{value} hari")
            data["sick_statement"] = data["sick_statement"].replace("3 hari", f"{value} hari")
    return data


def png(draw_text=True):
    image = Image.new("RGB", (600, 800), "white")
    if draw_text:
        draw = ImageDraw.Draw(image)
        draw.rectangle([40, 40, 560, 140], fill="#1e293b")
        draw.text((60, 200), "SURAT KETERANGAN SAKIT", fill="#1e293b")
    data = io.BytesIO()
    image.save(data, format="PNG")
    return data.getvalue()


def test_pass_scores_100_and_does_not_claim_authenticity():
    lookup = {"facility_status": "matched_live", "lookup_enabled": True,
              "matched_record": {"official_name": "Klinik Contoh Medika", "city": "Tangerang Selatan", "source": "google_places_live"},
              "doctor_lookup_status": "matched_at_facility",
              "doctor_lookup_enabled": True,
              "doctor_matched_record": {"doctor_name": "dr. Contoh Medika", "facility_name": "Klinik Contoh Medika", "matched_title": "dr. Contoh Medika - Klinik Contoh Medika", "source_url": "https://clinic.example.org/dokter/contoh", "evidence_level": "official_page", "page_status": "read", "location_status": "matched", "source": "web_search_live"}}
    decision = decide(result(), {"directory_lookup": lookup})
    assert decision["passed"] is True
    assert decision["status"] == "pass"
    assert decision["score"] == 100
    assert decision["threshold"] == PASS_THRESHOLD
    assert decision["hard_gates_passed"] is True
    assert decision["total_checks"] == 16
    assert decision["passed_count"] == 16
    assert decision["failed_checks"] == []
    assert decision["partial_checks"] == []
    assert decision["authenticity"] == "not_verified"
    assert decision["tampering"] == "not_assessed"


@pytest.mark.parametrize("kind", ["health_letter", "visit_letter", "blank_form", "receipt", "prescription", "unknown"])
def test_non_sick_and_unknown_documents_fail_boolean(kind):
    decision = decide(result(document_type=kind))
    assert decision["passed"] is False
    assert decision["status"] == "fail"
    assert "document_type" in decision["failed_checks"]


def test_fabricated_patient_issuer_or_evidence_cannot_pass():
    d1 = decide(result(patient_name="Nama yang tidak ada"))
    assert d1["passed"] is False and "patient_name" in d1["failed_checks"]

    d2 = decide(result(sick_statement="Isi yang tidak ada dalam teks"))
    assert d2["passed"] is False and "sick_statement" in d2["failed_checks"]

    d3 = decide(result(doctor_name="dr. Palsu", facility_name="RS Fiktif"))
    assert d3["passed"] is False and "issuer_present" in d3["failed_checks"]


def test_supporting_fields_not_in_text_are_nulled():
    decision = decide(result(
        letter_number="999/PALSU/2026",
        sip_number="999/SIP-PALSU",
        facility_address="Jl. Fiktif",
        issue_city="Kota Fiktif",
    ))
    assert decision["fields"]["letter_number"] is None
    assert decision["fields"]["sip_number"] is None
    assert decision["fields"]["facility_address"] is None
    assert decision["fields"]["issue_city"] is None


def test_joined_ocr_words_are_supported_without_fuzzy_name_guessing():
    joined = TEXT.replace("Klinik Contoh Medika", "KLINIKCONTOHMEDIKA")
    decision = decide(result(transcribed_text=joined))
    assert decision["passed"] is True


def test_date_contradictions_are_checked_in_python():
    d1 = decide(result(rest_days=2))
    assert d1["passed"] is False and "date_consistency" in d1["failed_checks"]

    d2 = decide(result(rest_start="2026-11-23"))
    assert d2["passed"] is False and "date_consistency" in d2["failed_checks"]


@pytest.mark.parametrize("raw_bad", ["31 Februari 2026", "31 February 2026", "February 30, 2026", "31 April 2026", "30/02/2026"])
def test_impossible_calendar_dates_fail_dates_valid(raw_bad):
    decision = decide(result(raw_rest_start=raw_bad))
    assert decision["passed"] is False
    assert "dates_valid" in decision["failed_checks"]


def test_english_sick_letter_dates_and_duration_are_supported():
    english_text = (
        "RSUD dr. Doris Sylvanus\nPatient: Patient Example\n"
        "The patient is sick and requires rest for 3 (three) days.\n"
        "From 14 August 2025 until 16 August 2025\nPalangka Raya, August 14, 2025\nDoctor: dr. Example"
    )
    raw = result(
        transcribed_text=english_text,
        patient_name="Patient Example",
        doctor_name="dr. Example",
        facility_name="RSUD dr. Doris Sylvanus",
        facility_address=None,
        facility_city=None,
        issue_city="Palangka Raya",
        stamp_text=None,
        letter_number=None,
        sip_number=None,
        raw_issue_date="August 14, 2025",
        raw_rest_start="14 August 2025",
        raw_rest_end="16 August 2025",
        raw_rest_days="3 (three) days",
        issue_date="2025-08-14",
        rest_start="2025-08-14",
        rest_end="2025-08-16",
        rest_days=3,
        sick_statement="The patient is sick and requires rest for 3 (three) days.",
    )
    decision = decide(raw)
    assert decision["passed"] is True
    assert decision["fields"]["rest_start"] == "2025-08-14"
    assert decision["fields"]["rest_end"] == "2025-08-16"
    assert decision["fields"]["rest_days"] == 3


def test_duration_limits_1_to_7_days_and_extended_tolerance():
    assert decide(result(rest_start="2026-11-20", rest_end="2026-11-20", rest_days=1))["passed"] is True
    assert decide(result(rest_start="2026-11-20", rest_end="2026-11-26", rest_days=7))["passed"] is True

    d_zero = decide(result(rest_start="2026-11-20", rest_end="2026-11-20", rest_days=0))
    assert d_zero["passed"] is False and "dates_valid" in d_zero["failed_hard_gates"]

    d_ten = decide(result(rest_start="2026-11-20", rest_end="2026-11-29", rest_days=10))
    assert d_ten["passed"] is True
    assert d_ten["score"] == 87
    assert "duration_reasonable" in d_ten["partial_checks"]

    d_forty = decide(result(rest_start="2026-11-01", rest_end="2026-12-10", rest_days=40))
    assert d_forty["passed"] is False and "duration_reasonable" in d_forty["failed_hard_gates"]


def test_issue_date_tolerance_and_extended_window():
    assert decide(result(issue_date="2026-11-17"))["passed"] is True
    assert decide(result(issue_date="2026-11-23"))["passed"] is True

    d_five = decide(result(issue_date="2026-11-15"))
    assert d_five["passed"] is True
    assert d_five["score"] == 87
    assert "issue_date_reasonable" in d_five["partial_checks"]

    d_far = decide(result(issue_date="2026-11-10"))
    assert d_far["passed"] is False and "issue_date_reasonable" in d_far["failed_hard_gates"]


def test_weighted_authorization_and_consistency_scenarios():
    # QR-TTE + stempel lolos pengesahan; tanpa pencarian fasilitas/dokter, total 92.
    d_qr = decide(result(has_signature=False, has_qr_code=True, has_stamp=True), {"qr_readable": {"detected": True}})
    assert d_qr["passed"] is True
    assert d_qr["score"] == 92

    # Pengesahan dokter tetap wajib; pencarian fasilitas/dokter belum tersedia.
    d_stamp_only_clean = decide(result(has_signature=False, has_qr_code=False, has_stamp=True))
    assert d_stamp_only_clean["score"] == 75
    assert d_stamp_only_clean["passed"] is False
    assert "authorization" in d_stamp_only_clean["failed_hard_gates"]

    # Hanya stempel + ada ketidaksesuaian/kejanggalan lain (misal durasi 10 hari -> 70 < 80) menjadi False.
    d_stamp_only_extended = decide(result(
        has_signature=False,
        has_qr_code=False,
        has_stamp=True,
        rest_start="2026-11-20",
        rest_end="2026-11-29",
        rest_days=10,
    ))
    assert d_stamp_only_extended["score"] == 70
    assert d_stamp_only_extended["passed"] is False

    # Hanya stempel + kontradiksi teks stempel vs kop -> 71 < 80 -> False.
    d_stamp_mismatch = decide(result(
        has_signature=False,
        has_qr_code=False,
        has_stamp=True,
        stamp_text="RS Lain Tidak Nyambung",
        transcribed_text=TEXT + "\nRS Lain Tidak Nyambung",
    ))
    assert d_stamp_mismatch["score"] == 71
    assert d_stamp_mismatch["passed"] is False
    assert "issuer_consistency" in d_stamp_mismatch["failed_checks"]

    # Tanpa TTD, tanpa QR, dan tanpa stempel selalu False (tanpa pencarian fasilitas/dokter skornya 57 < 80).
    d_none = decide(result(has_signature=False, has_qr_code=False, has_stamp=False))
    assert d_none["score"] == 57
    assert d_none["passed"] is False
    assert "authorization" in d_none["failed_checks"]

    # Kontradiksi kota terbit vs kota faskes memotong skor konsistensi.
    d_city_mismatch = decide(result(issue_city="Bandung", transcribed_text=TEXT + "\nBandung, 2026-11-20"))
    assert d_city_mismatch["score"] == 88
    assert "issuer_consistency" in d_city_mismatch["failed_checks"]


@pytest.mark.parametrize("overrides", [
    {"image_quality": "blurry"},
    {"image_quality": "dark_or_glare"},
    {"image_quality": "cropped"},
    {"cropped_critical_area": True},
])
def test_poor_image_quality_or_cropped_area_fails(overrides):
    decision = decide(result(**overrides))
    assert decision["passed"] is False
    assert "image_readable" in decision["failed_checks"]


@pytest.mark.parametrize("bad", [True, "3", -1])
def test_invalid_duration_type_is_not_silently_coerced(bad):
    with pytest.raises(ProviderError):
        decide(result(rest_days=bad))


def test_model_json_is_strict_and_no_arbitrary_code_is_executed():
    assert parse_json('```json\n{"ok": true}\n```') == {"ok": True}
    with pytest.raises(ProviderError):
        parse_json("__import__('os').system('anything')")
    with pytest.raises(ProviderError):
        parse_json("[]")


def test_provider_has_no_url_key_or_secret_in_browser_metadata():
    provider = BaselineProvider(Settings(independent_ocr_enabled=False, ai_detection_enabled=False, base_url="https://example.invalid/v1", api_key="private-test-key", model="qwen-38"))
    public = json.dumps(provider.public())
    assert "example.invalid" not in public and "private-test-key" not in public
    assert provider.public()["mode"] == "vision_llm"


def test_document_reader_prepares_images_and_detects_blank():
    reader = DocumentReader()
    settings = Settings(independent_ocr_enabled=False, ai_detection_enabled=False, )
    raw_doc = png(draw_text=True)
    doc = inspect_document(raw_doc, settings)
    prepared = reader.read(raw_doc, doc)
    assert prepared.method == "image_vision"
    assert len(prepared.images) == 1
    assert prepared.images[0].startswith("data:image/jpeg;base64,")
    assert prepared.signals["is_blank"] is False

    blank_raw = png(draw_text=False)
    blank_doc = inspect_document(blank_raw, settings)
    blank_prepared = reader.read(blank_raw, blank_doc)
    assert blank_prepared.signals["is_blank"] is True


class FakeProvider:
    model = "qwen-38"

    def public(self):
        return {"ready": True, "configured": True, "model": self.model, "provider": "Qwen", "mode": "vision_llm", "prompt_version": "test"}

    def check(self):
        return self.public()

    def analyze(self, images):
        assert isinstance(images, list) and len(images) >= 1
        return result(), {"model_ms": 1, "input_tokens": 20, "output_tokens": 20, "pages_sent": len(images)}


class FakeReader:
    def read(self, data, document):
        return PreparedDocument(
            images=["data:image/jpeg;base64,ZmFrZQ=="],
            method="synthetic_vision_reader",
            signals={"pages": 1, "ink_ratio": 0.05, "mean_luma": 240.0, "is_blank": False, "right_angle_suspected": False, "dark_suspected": False},
            preprocess_ms=1,
        )


@pytest.fixture
def client(tmp_path):
    app = create_app(Settings(independent_ocr_enabled=False, ai_detection_enabled=False, runtime=tmp_path, model="qwen-38"), provider=FakeProvider(), reader=FakeReader())
    with TestClient(app) as client:
        yield client


HEADERS = {"X-Medika-Request": "dashboard"}


def upload_and_wait(client, filename="test.png"):
    response = client.post("/api/runs", files={"file": (filename, png(), "image/png")}, headers=HEADERS)
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    for _ in range(100):
        run = client.get("/api/runs/" + run_id).json()
        if run["state"] not in {"queued", "running"}:
            return run
        time.sleep(.01)
    pytest.fail("Test job did not finish")


def test_upload_review_export_and_delete(client):
    run = upload_and_wait(client, "../../contoh.png")
    assert run["filename"] == "contoh.png"
    assert run["state"] == "completed" and run["result"]["passed"] is True
    assert run["result"]["score"] == 92
    assert run["result"]["passed_count"] == 14
    assert "storage_name" not in run
    assert client.get("/api/runs/" + run["id"] + "/file").status_code == 200
    response = client.put("/api/runs/" + run["id"] + "/review", json={"label": "needs_review", "note": "Catatan uji"}, headers=HEADERS)
    assert response.status_code == 200 and response.json()["label"] == "needs_review"
    export = client.get("/api/export").json()
    assert "ocr_text" not in export["runs"][0] and "storage_name" not in export["runs"][0]
    assert export["runs"][0]["model"] == "qwen-38"
    assert client.delete("/api/runs/" + run["id"], headers=HEADERS).status_code == 200
    assert client.get("/api/runs/" + run["id"]).status_code == 404
    assert client.get("/api/runs").json() == {"runs": []}


def test_forged_extension_does_not_pass_content_validation(client):
    response = client.post("/api/runs", files={"file": ("letter.png", b"this is not a picture", "image/png")}, headers=HEADERS)
    assert response.status_code == 422


def test_cross_site_and_unmarked_mutations_are_rejected(client):
    assert client.post("/api/provider/check").status_code == 403
    assert client.post("/api/provider/check", headers={**HEADERS, "Origin": "https://other.invalid"}).status_code == 403


def test_blank_document_is_not_sent_to_model(tmp_path):
    class BlankReader:
        def read(self, data, document):
            return PreparedDocument(
                images=["data:image/jpeg;base64,ZmFrZQ=="],
                method="image_vision",
                signals={"is_blank": True, "ink_ratio": 0.0},
                preprocess_ms=1,
            )

    class NeverCall(FakeProvider):
        def analyze(self, images):
            raise AssertionError("Model should not run on blank input")

    app = create_app(Settings(independent_ocr_enabled=False, ai_detection_enabled=False, runtime=tmp_path), provider=NeverCall(), reader=BlankReader())
    with TestClient(app) as c:
        run = upload_and_wait(c)
    assert run["state"] == "completed"
    assert run["result"]["passed"] is False
    assert run["result"]["status"] == "fail"
    assert run["metrics"]["model_called"] is False


def test_provider_failure_is_not_a_document_rejection(tmp_path):
    class Broken(FakeProvider):
        def analyze(self, images):
            raise ProviderError("Layanan model belum dapat dihubungi.")

    app = create_app(Settings(independent_ocr_enabled=False, ai_detection_enabled=False, runtime=tmp_path), provider=Broken(), reader=FakeReader())
    with TestClient(app) as c:
        run = upload_and_wait(c)
    assert run["state"] == "failed" and run["result"] is None


@pytest.mark.parametrize("recover", [True, False])
def test_real_provider_truncation_recovery_through_upload_api(tmp_path, monkeypatch, recover):
    provider = BaselineProvider(Settings(independent_ocr_enabled=False, ai_detection_enabled=False, model="qwen-38"))
    provider.last_verified = time.time()
    attempts = []

    def model_response(method, route, **kwargs):
        attempts.append(kwargs["json"]["max_tokens"])
        complete = recover and len(attempts) == 2
        return httpx.Response(200, json={"choices": [{
            "finish_reason": "stop" if complete else "length",
            "message": {"content": json.dumps(result()) if complete else '{"document_type":'},
        }]})

    monkeypatch.setattr(provider, "_request", model_response)
    app = create_app(Settings(independent_ocr_enabled=False, ai_detection_enabled=False, runtime=tmp_path), provider=provider, reader=FakeReader())
    with TestClient(app) as c:
        run = upload_and_wait(c)
    assert attempts == [8192, 16384]
    if recover:
        assert run["state"] == "completed"
        assert run["ocr_text"] == TEXT
        assert run["result"]["passed"] is True and run["result"]["score"] == 92
    else:
        assert run["state"] == "failed" and run["result"] is None
        assert "terpotong" in run["error"]


def test_ui_and_assets_are_served_with_private_headers(client):
    response = client.get("/")
    assert response.status_code == 200 and "Rehat" in response.text
    assert '<html lang="en">' in response.text
    assert response.headers["cache-control"] == "no-store"
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/.env").status_code == 404
    health = client.get("/api/health").json()
    assert health["provider"]["model"] == "qwen-38"
    assert health["policy_version"] == "medika-decision-v17"
    assert health["max_pages"] == 10
    assert "directory" in health
    assert health["directory"]["mode"] == "pure_live"
    assert health["directory"]["scope"] == "indonesia"
    assert health["concurrency"] == {"max_workers": 4, "max_queue": 24}


def test_atomic_store_survives_restart_and_marks_interrupted_jobs(tmp_path):
    store = Store(tmp_path)
    record = {"id": "MDK-ABCDEF", "filename": "contoh.png", "mime": "image/png", "size": 123,
              "pages": 1, "created_at": "2026-11-27T00:00:00+00:00", "state": "queued", "stage": "queued", "storage_name": "MDK-ABCDEF.png"}
    store.create(record)
    restarted = Store(tmp_path)
    assert restarted.get("MDK-ABCDEF")["state"] == "failed"
    assert "dimulai ulang" in restarted.get("MDK-ABCDEF")["error"]
    restarted.update("MDK-ABCDEF", state="completed", result=json.dumps({"status": "pass"}), label="pass")
    again = Store(tmp_path)
    assert again.get("MDK-ABCDEF")["label"] == "pass"
    assert again.get("MDK-ABCDEF")["result"]["status"] == "pass"
    assert not list((tmp_path / "records").glob(".pending-*"))


def test_public_check_sick_letter_boolean_api(tmp_path):
    settings = Settings(independent_ocr_enabled=False, ai_detection_enabled=False, runtime=tmp_path)
    sample_path = tmp_path / "surat.png"
    sample_path.write_bytes(png(draw_text=True))
    blank_path = tmp_path / "blank.png"
    blank_path.write_bytes(png(draw_text=False))

    class PassProvider(FakeProvider):
        pass

    class StampOnlyProvider(FakeProvider):
        def analyze(self, images):
            return result(has_signature=False, has_qr_code=False, has_stamp=True), {"model_ms": 1}

    class ReceiptProvider(FakeProvider):
        def analyze(self, images):
            return result(document_type="receipt"), {"model_ms": 1}

    class BrokenProvider(FakeProvider):
        def analyze(self, images):
            raise ProviderError("Layanan model belum dapat dihubungi.")

    assert check_sick_letter(sample_path, settings=settings, provider=PassProvider()) is True
    assert check_sick_letter(sample_path, settings=settings, provider=StampOnlyProvider()) is False
    assert check_sick_letter(sample_path, settings=settings, provider=ReceiptProvider()) is False
    assert check_sick_letter(blank_path, settings=settings, provider=BrokenProvider()) is False

    detailed = analyze_sick_letter(sample_path, settings=settings, provider=StampOnlyProvider())
    assert detailed["passed"] is False and detailed["score"] == 75
    assert "authorization" in detailed["failed_hard_gates"]

    with pytest.raises(DocumentError):
        check_sick_letter(tmp_path / "tidak_ada.png", settings=settings, provider=PassProvider())

    with pytest.raises(ProviderError):
        check_sick_letter(sample_path, settings=settings, provider=BrokenProvider())


def png_with_qr(qr_payload: str) -> bytes:
    encoder = cv2.QRCodeEncoder.create()
    qr_gray = encoder.encode(qr_payload)
    qr_big = cv2.resize(qr_gray, (180, 180), interpolation=cv2.INTER_NEAREST)
    qr_pil = Image.fromarray(qr_big).convert("RGB")
    canvas = Image.new("RGB", (700, 900), "white")
    draw = ImageDraw.Draw(canvas)
    draw.text((40, 40), "RS SYARIF HIDAYATULLAH", fill="#0f172a")
    canvas.paste(qr_pil, (460, 650))
    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


def test_local_qr_decoder_extracts_payload_and_domain():
    raw_doc = png_with_qr("https://verifikasi.rssyarifhidayatullah.example/sks/001")
    settings = Settings(independent_ocr_enabled=False, ai_detection_enabled=False, )
    doc = inspect_document(raw_doc, settings)
    prepared = DocumentReader().read(raw_doc, doc)
    qr = prepared.signals["qr_decode"]
    assert qr["detected"] is True
    assert qr["decoded_text"] == "https://verifikasi.rssyarifhidayatullah.example/sks/001"
    assert qr["domain"] == "verifikasi.rssyarifhidayatullah.example"


def test_google_places_quota_guard_and_live_adapter(monkeypatch, tmp_path):
    from medika.directory import _billing_month_iso

    guard = PlacesQuotaGuard(tmp_path)
    assert guard.used_monthly("google_places") == 0
    assert guard.used_daily("google_places") == 0
    assert guard.remaining_monthly("google_places", 3) == 3
    assert guard.remaining_daily("google_places", 2) == 2

    # Daily limit blocks on 3rd call even when monthly limit has room.
    assert guard.consume("google_places", monthly_limit=3, daily_limit=2) is True
    assert guard.consume("google_places", monthly_limit=3, daily_limit=2) is True
    assert guard.consume("google_places", monthly_limit=3, daily_limit=2) is False
    assert guard.used_daily("google_places") == 2
    assert guard.used_monthly("google_places") == 2

    # Day rollover resets daily count while preserving monthly count within the same billing month.
    quota_file = tmp_path / "directory" / "quota.json"
    quota_file.write_text(json.dumps({
        "month": _billing_month_iso(),
        "month_counts": {"google_places": 2},
        "date": "1999-01-01",
        "day_counts": {"google_places": 2},
    }), encoding="utf-8")
    assert guard.used_daily("google_places") == 0
    assert guard.used_monthly("google_places") == 2
    assert guard.consume("google_places", monthly_limit=3, daily_limit=2) is True
    # Now monthly limit (3) is reached -> blocked even though daily (1 < 2) has room.
    assert guard.consume("google_places", monthly_limit=3, daily_limit=2) is False

    # Month rollover resets monthly and daily counters automatically.
    quota_file.write_text(json.dumps({
        "month": "1999-01",
        "month_counts": {"google_places": 4500},
        "date": "1999-01-31",
        "day_counts": {"google_places": 150},
    }), encoding="utf-8")
    assert guard.used_monthly("google_places") == 0
    assert guard.used_daily("google_places") == 0

    # Legacy DailyQuotaGuard file format resets cleanly.
    quota_file.write_text(json.dumps({"date": "1999-01-01", "counts": {"tomtom": 2000}}), encoding="utf-8")
    assert guard.used_monthly("google_places") == 0
    assert guard.remaining_monthly("google_places", 2) == 2

    # FieldMask must strictly stay on Text Search Pro (5,000/mo free tier), never Enterprise fields or '*'.
    mask_fields = {f.strip() for f in GooglePlacesAdapter.FIELD_MASK.split(",") if f.strip()}
    assert "*" not in mask_fields
    for enterprise_field in (
        "places.websiteUri",
        "places.nationalPhoneNumber",
        "places.internationalPhoneNumber",
        "places.regularOpeningHours",
        "places.reviews",
        "places.rating",
    ):
        assert enterprise_field not in mask_fields

    google_requests: list[tuple[str, dict, dict]] = []

    class FakeResponse:
        def __init__(self, payload, status_code=200):
            self._payload = payload
            self.status_code = status_code
            self.is_success = 200 <= status_code < 300

        def json(self):
            return self._payload

    def addr_comp(long_text, types, short_text=None):
        return {"longText": long_text, "shortText": short_text or long_text, "types": types}

    class FakeGoogleClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None, headers=None):
            google_requests.append((url, dict(json or {}), dict(headers or {})))
            return FakeResponse({
                "places": [
                    {
                        "id": "sub-1",
                        "displayName": {"text": "IGD RSUP Dr Hasan Sadikin"},
                        "primaryType": "hospital",
                        "types": ["hospital", "health"],
                        "formattedAddress": "Jl. Pasteur No. 38, Bandung, Jawa Barat",
                        "addressComponents": [
                            addr_comp("Kota Bandung", ["administrative_area_level_2"]),
                            addr_comp("Jawa Barat", ["administrative_area_level_1"]),
                            addr_comp("Indonesia", ["country"], "ID"),
                        ],
                    },
                    {
                        "id": "bdg-1",
                        "displayName": {"text": "RSUP Dr. Hasan Sadikin"},
                        "primaryType": "hospital",
                        "types": ["hospital", "health"],
                        "formattedAddress": "Jl. Pasteur No. 38, Bandung, Jawa Barat",
                        "addressComponents": [
                            addr_comp("Bandung", ["administrative_area_level_2"]),
                            addr_comp("Jawa Barat", ["administrative_area_level_1"]),
                            addr_comp("Indonesia", ["country"], "ID"),
                        ],
                    },
                    {
                        "id": "my-1",
                        "displayName": {"text": "RSUP Dr. Hasan Sadikin"},
                        "primaryType": "hospital",
                        "types": ["hospital"],
                        "formattedAddress": "Kuala Lumpur, Malaysia",
                        "addressComponents": [
                            addr_comp("Kuala Lumpur", ["locality"]),
                            addr_comp("Malaysia", ["country"], "MY"),
                        ],
                    },
                ]
            })

    assert facility_similarity("RS Pondok Indah", "Pondok Indah Hospital") >= 0.9
    assert facility_similarity("Klinik Pondok Indah", "Pondok Indah Hospital") == 0.0
    assert facility_similarity("RSUD Tarakan", "RSUD Tarakan Jakarta") >= 0.9

    monkeypatch.setattr(httpx, "Client", FakeGoogleClient)
    # 1) Default scope="indonesia": accepts hospitals outside Jabodetabek, filters non-ID, prefers main building over subunit IGD.
    google_id = GooglePlacesAdapter(
        "google-test-key",
        quota=PlacesQuotaGuard(tmp_path / "google_id"),
        monthly_limit=2,
        daily_limit=2,
        scope="indonesia",
    )
    records_id, note_id = google_id.lookup("RSUP Dr. Hasan Sadikin", "Bandung")
    assert note_id is None
    assert len(records_id) == 2
    assert records_id[0]["official_name"] == "RSUP Dr. Hasan Sadikin"
    assert records_id[0]["city"] == "Bandung"
    assert records_id[0]["source"] == "google_places_live"
    req_url_id, req_body_id, req_hdr_id = google_requests[0]
    assert req_url_id == "https://places.googleapis.com/v1/places:searchText"
    assert "google-test-key" not in req_url_id and "google-test-key" not in json.dumps(req_body_id)
    assert req_hdr_id["X-Goog-Api-Key"] == "google-test-key"
    assert req_hdr_id["X-Goog-FieldMask"] == GooglePlacesAdapter.FIELD_MASK
    assert req_body_id["regionCode"] == "ID"
    assert req_body_id["languageCode"] == "id"
    assert req_body_id["pageSize"] == 10
    assert "locationRestriction" not in req_body_id

    # 2) Optional scope="jabodetabek": adds locationRestriction.rectangle and filters out Bandung.
    google_jkt = GooglePlacesAdapter(
        "google-test-key",
        quota=PlacesQuotaGuard(tmp_path / "google_jkt"),
        monthly_limit=2,
        daily_limit=2,
        scope="jabodetabek",
    )
    records, note = google_jkt.lookup("RS Contoh Medika", "Jakarta Selatan")
    assert note is None
    assert len(records) == 0

    class FakeGoogleJktClient(FakeGoogleClient):
        def post(self, url, json=None, headers=None):
            google_requests.append((url, dict(json or {}), dict(headers or {})))
            return FakeResponse({
                "places": [
                    {
                        "id": "caf-1",
                        "displayName": {"text": "Cafetaria RS Contoh Medika"},
                        "primaryType": "cafe",
                        "types": ["cafe", "restaurant"],
                        "formattedAddress": "Jl. Kemang Raya, Jakarta Selatan",
                        "addressComponents": [
                            addr_comp("Jakarta Selatan", ["administrative_area_level_2"]),
                            addr_comp("DKI Jakarta", ["administrative_area_level_1"]),
                            addr_comp("Indonesia", ["country"], "ID"),
                        ],
                    },
                    {
                        "id": "pharm-1",
                        "displayName": {"text": "RS Contoh Medika Apotek"},
                        "primaryType": "pharmacy",
                        "types": ["pharmacy", "health"],
                        "formattedAddress": "Jl. Sehat, Jakarta Selatan",
                        "addressComponents": [
                            addr_comp("Jakarta Selatan", ["administrative_area_level_2"]),
                            addr_comp("DKI Jakarta", ["administrative_area_level_1"]),
                            addr_comp("Indonesia", ["country"], "ID"),
                        ],
                    },
                    {
                        "id": "outside-1",
                        "displayName": {"text": "RS Contoh Medika"},
                        "primaryType": "hospital",
                        "types": ["hospital"],
                        "formattedAddress": "Jl. Asia Afrika, Bandung",
                        "addressComponents": [
                            addr_comp("Kota Bandung", ["administrative_area_level_2"]),
                            addr_comp("Jawa Barat", ["administrative_area_level_1"]),
                            addr_comp("Indonesia", ["country"], "ID"),
                        ],
                    },
                    {
                        "id": "jkt-1",
                        "displayName": {"text": "Contoh Medika Hospital"},
                        "primaryType": "hospital",
                        "types": ["hospital", "health"],
                        "formattedAddress": "Jl. Kemang Raya No. 5, Kebayoran Lama, Jakarta",
                        "addressComponents": [
                            addr_comp("Kebayoran Lama", ["administrative_area_level_3"]),
                            addr_comp("Jakarta", ["locality"]),
                            addr_comp("DKI Jakarta", ["administrative_area_level_1"]),
                            addr_comp("Indonesia", ["country"], "ID"),
                        ],
                    },
                ]
            })

    monkeypatch.setattr(httpx, "Client", FakeGoogleJktClient)
    google_run = GooglePlacesAdapter(
        "google-test-key",
        quota=PlacesQuotaGuard(tmp_path / "google_run"),
        monthly_limit=1,
        daily_limit=1,
        scope="jabodetabek",
    )
    records, note = google_run.lookup("RS Contoh Medika", "Jakarta Selatan")
    assert note is None
    assert len(records) == 1
    assert records[0]["official_name"] == "Contoh Medika Hospital"
    assert records[0]["city"] == "Jakarta Selatan"
    assert records[0]["source"] == "google_places_live"
    assert not (tmp_path / "google_run" / "directory" / "facilities_snapshot.json").exists()
    assert not (tmp_path / "google_run" / "directory" / "live_cache.json").exists()

    req_url, req_body, _ = google_requests[-1]
    assert req_body["textQuery"] == "RS Contoh Medika Jakarta Selatan"
    rect = req_body["locationRestriction"]["rectangle"]
    assert rect["low"] == {"latitude": -6.75, "longitude": 106.35}
    assert rect["high"] == {"latitude": -5.45, "longitude": 107.25}
    assert "Pasien" not in req_url and "Pasien" not in json.dumps(req_body)

    # Hard cap blocks further Google Places calls without making any HTTP request.
    reqs_before_cap = len(google_requests)
    blocked_records, blocked_note = google_run.lookup("RS Contoh Medika", "Jakarta Selatan")
    assert blocked_records == []
    assert blocked_note == "quota_exceeded"
    assert len(google_requests) == reqs_before_cap

    # Ensure non-DKI city named "Makassar" is never mistaken for Jakarta Timur kecamatan "Makasar".
    class FakeGoogleMakassarClient(FakeGoogleClient):
        def post(self, url, json=None, headers=None):
            google_requests.append((url, dict(json or {}), dict(headers or {})))
            return FakeResponse({
                "places": [
                    {
                        "id": "mks-1",
                        "displayName": {"text": "RS Wahidin Sudirohusodo"},
                        "primaryType": "hospital",
                        "types": ["hospital"],
                        "formattedAddress": "Kecamatan Makassar, Sulawesi Selatan",
                        "addressComponents": [
                            addr_comp("Makassar", ["administrative_area_level_2"]),
                            addr_comp("Sulawesi Selatan", ["administrative_area_level_1"]),
                            addr_comp("Indonesia", ["country"], "ID"),
                        ],
                    },
                ]
            })

    monkeypatch.setattr(httpx, "Client", FakeGoogleMakassarClient)
    mks_records, mks_note = GooglePlacesAdapter("google-test-key", scope="indonesia").lookup(
        "RS Wahidin Sudirohusodo", "Makassar"
    )
    assert mks_note is None and len(mks_records) == 1 and mks_records[0]["city"] == "Makassar"

    # Empty `{}` payload is valid zero-results in Places API (New); unexpected dict is schema_error; 429 is quota_exceeded.
    class FakeGoogleEdgeClient(FakeGoogleClient):
        responses = [
            FakeResponse({}),
            FakeResponse({"unexpected": True}),
            FakeResponse({"error": {"code": 429}}, status_code=429),
        ]

        def post(self, url, json=None, headers=None):
            return self.responses.pop(0)

    monkeypatch.setattr(httpx, "Client", FakeGoogleEdgeClient)
    edge_adapter = GooglePlacesAdapter("google-test-key", scope="indonesia")
    assert edge_adapter.lookup("Klinik Tidak Ada", "Jakarta") == ([], None)
    assert edge_adapter.lookup("Klinik Error Skema", "Jakarta") == ([], "schema_error")
    assert edge_adapter.lookup("Klinik Rate Limit", "Jakarta") == ([], "quota_exceeded")


def test_adaptive_entity_directory_and_decision_v8(tmp_path):
    assert POLICY_VERSION == "medika-decision-v17"

    google_calls: list[tuple[str, str | None]] = []

    class MockGooglePlacesAdapter:
        def __init__(self, quota: PlacesQuotaGuard, monthly_limit: int = 10, daily_limit: int = 10):
            self.quota = quota
            self.monthly_limit = monthly_limit
            self.daily_limit = daily_limit

        def is_configured(self) -> bool:
            return True

        def lookup(self, facility_name, city=None):
            google_calls.append((facility_name, city))
            if not self.quota.consume(
                "google_places",
                monthly_limit=self.monthly_limit,
                daily_limit=self.daily_limit,
            ):
                return [], "quota_exceeded"
            if "Syarif" in facility_name:
                return [{
                    "official_name": "RS Syarif Hidayatullah",
                    "facility_type": "RS",
                    "city": "Kota Tangerang Selatan",
                    "province": "Banten",
                    "address": "Jl. Ir H. Juanda No. 95, Ciputat, Tangerang Selatan",
                    "facility_code": "gp-1",
                    "source": "google_places_live",
                    "source_authority": "live_places_directory",
                }], None
            if "Harapan Konflik" in facility_name:
                return [{
                    "official_name": "RS Harapan Konflik",
                    "facility_type": "RS",
                    "city": "Jakarta Pusat",
                    "province": "DKI Jakarta",
                    "address": "Jakarta Pusat",
                    "facility_code": "gp-2",
                    "source": "google_places_live",
                    "source_authority": "live_places_directory",
                }], None
            if "Melati" in facility_name:
                return [{
                    "official_name": "Klinik Pratama Melati",
                    "facility_type": "Klinik",
                    "city": "Kota Depok",
                    "province": "Jawa Barat",
                    "address": "Jl. Margonda, Depok",
                    "facility_code": "gp-3",
                    "source": "google_places_live",
                    "source_authority": "live_places_directory",
                }], None
            if "Soetomo" in facility_name:
                return [{
                    "official_name": "RSUD Dr. Soetomo",
                    "facility_type": "RS",
                    "city": "Surabaya",
                    "province": "Jawa Timur",
                    "address": "Surabaya, Jawa Timur",
                    "facility_code": "gp-4",
                    "source": "google_places_live",
                    "source_authority": "live_places_directory",
                }], None
            if "Sardjito" in facility_name:
                return [{
                    "official_name": "RSUP Dr. Sardjito",
                    "facility_type": "RS",
                    "city": "Sleman",
                    "province": "DI Yogyakarta",
                    "address": "Sleman, DI Yogyakarta",
                    "facility_code": "gp-5",
                    "source": "google_places_live",
                    "source_authority": "live_places_directory",
                }], None
            return [], None

    quota = PlacesQuotaGuard(tmp_path)
    google = MockGooglePlacesAdapter(quota, monthly_limit=10, daily_limit=10)
    directory = EntityDirectory(
        Settings(independent_ocr_enabled=False, ai_detection_enabled=False, runtime=tmp_path, live_directory=True),
        google_adapter=google,
        quota=quota,
    )

    # 1. Kecocokan Google Places tidak dapat menggantikan pengesahan dokter yang hilang.
    stamp_only = result(
        has_signature=False,
        has_qr_code=False,
        has_stamp=True,
        facility_name="RS Syarif Hidayatullah",
        stamp_text=None,
        issue_city=None,
        transcribed_text=TEXT.replace("Klinik Contoh Medika", "RS Syarif Hidayatullah"),
    )
    dir_match = directory.verify(stamp_only)
    assert dir_match["facility_status"] == "matched_live"
    assert dir_match["lookup_provider"] == "google_places_live"
    assert dir_match["lookup_scope"] == "indonesia"
    d_match = decide(stamp_only, {"directory_lookup": dir_match})
    assert d_match["passed"] is False and d_match["score"] == 75
    assert "authorization" in d_match["failed_hard_gates"]

    # 2. Pada default scope="indonesia", RS Surabaya dan Yogyakarta (Sleman, DI Yogyakarta) aktif dicari.
    surabaya_letter = result(
        facility_name="RSUD Dr. Soetomo",
        facility_city="Surabaya",
        issue_city="Surabaya",
        facility_address="Jl. Mayjen Prof. Dr. Moestopo, Surabaya",
        stamp_text="RSUD Dr. Soetomo",
        transcribed_text=TEXT.replace("Klinik Contoh Medika", "RSUD Dr. Soetomo").replace("Tangerang Selatan", "Surabaya"),
    )
    dir_sby = directory.verify(surabaya_letter)
    assert dir_sby["facility_status"] == "matched_live"
    assert dir_sby["lookup_provider"] == "google_places_live"
    assert decide(surabaya_letter, {"directory_lookup": dir_sby})["passed"] is True

    yogya_letter = result(
        facility_name="RSUP Dr. Sardjito",
        facility_city="Yogyakarta",
        issue_city="Yogyakarta",
        facility_address="Jl. Kesehatan, Yogyakarta",
        stamp_text="RSUP Dr. Sardjito",
        transcribed_text=TEXT.replace("Klinik Contoh Medika", "RSUP Dr. Sardjito").replace("Tangerang Selatan", "Yogyakarta"),
    )
    dir_yogya = directory.verify(yogya_letter)
    assert dir_yogya["facility_status"] == "matched_region"
    assert decide(yogya_letter, {"directory_lookup": dir_yogya})["passed"] is True

    # 2b. Mode opsional directory_scope="jabodetabek" menandai luar Jabodetabek sebagai out_of_scope tanpa memanggil API.
    jkt_only_dir = EntityDirectory(
        Settings(independent_ocr_enabled=False, ai_detection_enabled=False, runtime=tmp_path / "jkt_only", live_directory=True, directory_scope="jabodetabek"),
        google_adapter=google,
        quota=quota,
    )
    calls_before_outside = len(google_calls)
    dir_outside = jkt_only_dir.verify(surabaya_letter)
    assert dir_outside["facility_status"] == "out_of_scope"
    assert len(google_calls) == calls_before_outside
    assert decide(surabaya_letter, {"directory_lookup": dir_outside})["passed"] is True

    # 3. Klinik di Jabodetabek (Depok) cocok melalui Google Places.
    new_clinic = result(
        facility_name="Klinik Pratama Melati",
        facility_city="Depok",
        issue_city="Depok",
        facility_address="Jl. Margonda, Depok",
        stamp_text="Klinik Pratama Melati",
        transcribed_text=TEXT.replace("Klinik Contoh Medika", "Klinik Pratama Melati").replace("Tangerang Selatan", "Depok"),
    )
    dir_depok = directory.verify(new_clinic)
    assert dir_depok["facility_status"] == "matched_live"
    assert dir_depok["lookup_provider"] == "google_places_live"
    assert ("Klinik Pratama Melati", "Depok") in google_calls

    # 4. Konflik kota dari peta publik menjadi reference_conflict (non-blocking, bukan city_mismatch).
    conflict_letter = result(
        facility_name="RS Harapan Konflik",
        facility_city="Bekasi",
        issue_city="Bekasi",
        facility_address="Jl. Ahmad Yani, Bekasi",
        stamp_text="RS Harapan Konflik",
        transcribed_text=TEXT.replace("Klinik Contoh Medika", "RS Harapan Konflik").replace("Tangerang Selatan", "Bekasi"),
    )
    dir_conflict = directory.verify(conflict_letter)
    assert dir_conflict["facility_status"] == "reference_conflict"
    assert decide(conflict_letter, {"directory_lookup": dir_conflict})["passed"] is True

    # 5. Klinik tak dikenal tetap netral -> True.
    unknown_clinic = result(
        facility_name="Klinik Mandiri Harapan Baru",
        facility_city="Bogor",
        issue_city="Bogor",
        facility_address="Jl. Pajajaran, Bogor",
        stamp_text="Klinik Mandiri Harapan Baru",
        transcribed_text=TEXT.replace("Klinik Contoh Medika", "Klinik Mandiri Harapan Baru").replace("Tangerang Selatan", "Bogor"),
    )
    dir_unknown = directory.verify(unknown_clinic)
    assert dir_unknown["facility_status"] == "unverified"
    assert decide(unknown_clinic, {"directory_lookup": dir_unknown})["passed"] is True

    # 6. Saat kuota harian/bulanan Google Places habis -> quota_exceeded (tetap non-blocking).
    capped_quota = PlacesQuotaGuard(tmp_path / "capped")
    capped_dir = EntityDirectory(
        Settings(independent_ocr_enabled=False, ai_detection_enabled=False, runtime=tmp_path / "capped", live_directory=True),
        google_adapter=MockGooglePlacesAdapter(capped_quota, monthly_limit=0, daily_limit=0),
        quota=capped_quota,
    )
    dir_quota = capped_dir.verify(unknown_clinic)
    assert dir_quota["facility_status"] == "quota_exceeded"
    assert decide(unknown_clinic, {"directory_lookup": dir_quota})["passed"] is True

    # 7. End-to-end check_sick_letter uses QR decode + EntityDirectory.
    qr_path = tmp_path / "qr_surat.png"
    qr_path.write_bytes(png_with_qr("https://verifikasi.rssyarifhidayatullah.example/sks/123"))

    class QrLetterProvider(FakeProvider):
        def analyze(self, images):
            return result(
                has_signature=False,
                has_qr_code=True,
                has_stamp=True,
                facility_name="RS Syarif Hidayatullah",
                stamp_text="RS Syarif Hidayatullah",
                transcribed_text=TEXT.replace("Klinik Contoh Medika", "RS Syarif Hidayatullah"),
            ), {"model_ms": 1}

    assert check_sick_letter(qr_path, settings=Settings(independent_ocr_enabled=False, ai_detection_enabled=False, runtime=tmp_path), provider=QrLetterProvider(), directory=directory) is True


def _sample_pil_image(fill="#1e293b") -> Image.Image:
    image = Image.new("RGB", (400, 500), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle([20, 20, 380, 90], fill=fill)
    draw.text((30, 140), "SURAT KETERANGAN SAKIT", fill=fill)
    return image


@pytest.mark.parametrize("pil_fmt,expected_mime,expected_ext", [
    ("WEBP", "image/webp", ".webp"),
    ("BMP", "image/bmp", ".bmp"),
    ("TIFF", "image/tiff", ".tif"),
    ("GIF", "image/gif", ".gif"),
    ("HEIF", "image/heic", ".heic"),
])
def test_extended_image_formats_are_accepted_and_prepared(pil_fmt, expected_mime, expected_ext):
    buf = io.BytesIO()
    _sample_pil_image().save(buf, format=pil_fmt)
    raw_bytes = buf.getvalue()
    settings = Settings(independent_ocr_enabled=False, ai_detection_enabled=False, )
    doc = inspect_document(raw_bytes, settings)
    assert doc.mime == expected_mime
    assert doc.extension == expected_ext
    assert doc.pages == 1
    prepared = DocumentReader().read(raw_bytes, doc)
    assert len(prepared.images) == 1
    assert prepared.images[0].startswith("data:image/jpeg;base64,")
    assert prepared.signals["is_blank"] is False


def test_animated_gif_is_rejected_while_multipage_tiff_is_supported():
    anim_buf = io.BytesIO()
    f1 = _sample_pil_image("#1e293b")
    f2 = _sample_pil_image("#0f766e")
    f1.save(anim_buf, format="GIF", save_all=True, append_images=[f2], duration=100, loop=0)
    with pytest.raises(DocumentError):
        inspect_document(anim_buf.getvalue(), Settings(independent_ocr_enabled=False, ai_detection_enabled=False, ))

    tiff_buf = io.BytesIO()
    f1.save(tiff_buf, format="TIFF", save_all=True, append_images=[f2])
    tiff_bytes = tiff_buf.getvalue()
    doc = inspect_document(tiff_bytes, Settings(independent_ocr_enabled=False, ai_detection_enabled=False, ))
    assert doc.mime == "image/tiff" and doc.pages == 2
    prepared = DocumentReader().read(tiff_bytes, doc)
    assert prepared.method == "tiff_multipage_vision"
    assert len(prepared.images) == 2


def test_multipage_pdf_over_3_pages_is_evaluated_per_page(tmp_path):
    pages = [_sample_pil_image() for _ in range(5)]
    pdf_path = tmp_path / "lima_halaman.pdf"
    pages[0].save(pdf_path, format="PDF", save_all=True, append_images=pages[1:])

    settings = Settings(independent_ocr_enabled=False, ai_detection_enabled=False, runtime=tmp_path)
    doc = inspect_document(pdf_path.read_bytes(), settings)
    assert doc.mime == "application/pdf" and doc.pages == 5

    class AllPassPerPageProvider(FakeProvider):
        def __init__(self):
            self.calls = 0

        def analyze(self, images):
            assert len(images) == 1
            self.calls += 1
            return result(patient_name="Pasien Contoh"), {"model_ms": 2, "input_tokens": 10, "output_tokens": 10, "pages_sent": 1}

    p_all = AllPassPerPageProvider()
    res_all = analyze_sick_letter(pdf_path, settings=settings, provider=p_all)
    assert p_all.calls == 5
    assert res_all["passed"] is True
    assert res_all["score"] == 92
    assert len(res_all["page_results"]) == 5
    assert res_all["pages_checked"] == 5
    assert res_all["total_checks"] == 16 and res_all["passed_count"] == 14

    class OneInvalidPerPageProvider(FakeProvider):
        def __init__(self):
            self.calls = 0

        def analyze(self, images):
            self.calls += 1
            if self.calls == 4:
                return result(document_type="receipt", patient_name="Pasien Lain", transcribed_text=TEXT.replace("Pasien Contoh", "Pasien Lain")), {"model_ms": 2, "input_tokens": 10, "output_tokens": 10, "pages_sent": 1}
            return result(), {"model_ms": 2, "input_tokens": 10, "output_tokens": 10, "pages_sent": 1}

    p_fail = OneInvalidPerPageProvider()
    res_fail = analyze_sick_letter(pdf_path, settings=settings, provider=p_fail)
    assert p_fail.calls == 5
    assert res_fail["passed"] is False
    assert res_fail["failed_checks"] == ["document_consistency"]
    assert res_fail["pages_checked"] == 5
    assert check_sick_letter(pdf_path, settings=settings, provider=OneInvalidPerPageProvider()) is False


def test_model_registry_only_allows_deepseek_baseline(tmp_path):
    settings = Settings(independent_ocr_enabled=False, ai_detection_enabled=False, runtime=tmp_path)
    app = create_app(settings, provider=FakeProvider(), reader=FakeReader())
    with TestClient(app) as c:
        health = c.get("/api/health").json()
        assert health["default_model"] == "qwen-38"
        assert [m["id"] for m in health["models"]] == ["qwen-38"]

        for disallowed in ("http://evil.invalid/model", "medgemma"):
            bad = c.post("/api/runs", data={"model": disallowed}, files={"file": ("test.png", png(), "image/png")}, headers=HEADERS)
            assert bad.status_code == 422

        resp = c.post("/api/runs", files={"file": ("test.png", png(), "image/png")}, headers=HEADERS)
        assert resp.status_code == 202
        run_id = resp.json()["id"]
        for _ in range(100):
            run = c.get("/api/runs/" + run_id).json()
            if run["state"] not in {"queued", "running"}:
                break
            time.sleep(.01)
        assert run["state"] == "completed"
        assert run["model_profile"] == "qwen-38"
        assert run["model_label"] == "DeepSeek V4.1 Flash (qwen-38)"
        assert run["model"] == "qwen-38"
