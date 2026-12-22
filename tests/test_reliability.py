import io
import json

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter
from fastapi.testclient import TestClient

from medika.analysis import decide
from medika.app import create_app
from medika.config import Settings
from medika.detector import LocalAIDetector, preprocess
from medika.directory import EntityDirectory, LocalDoctorVerifier, facility_similarity, location_matches, qr_matches_issuer
from medika.documents import DocumentReader, PreparedDocument, inspect_document
from medika.provider import ProviderError
from medika.store import Store
from medika.verifier import evaluate_prepared_document
from test_baseline import result, TEXT, FakeProvider, FakeReader, upload_and_wait
from scripts.calibrate_detector import choose_threshold, metrics, validate_rows


class FakeDetector:
    def __init__(self, score=0.01):
        self.score = score
        self.calls = 0

    def public(self):
        return {"enabled": True, "available": True, "threshold": 0.95}

    def analyze(self, prepared):
        self.calls += 1
        return {**self.public(), "status": "completed", "score": self.score}


def test_missing_end_and_missing_duration_are_calculated_from_supported_quotes():
    raw = result(rest_days=1, rest_end=None)
    decision = decide(raw)
    assert decision["passed"] is True
    assert decision["fields"]["rest_end"] == decision["fields"]["rest_start"]
    assert decision["fields"]["raw_rest_end"] is None
    assert decision["evidence"]["rest_end"]["source"] == "calculated"
    raw = result()
    raw.update(rest_days=None, raw_rest_days=None)
    decision = decide(raw)
    assert decision["passed"] is True and decision["fields"]["rest_days"] == 3
    assert decision["evidence"]["rest_days"]["source"] == "calculated"


def test_issue_date_is_not_implicitly_reused_as_rest_start():
    raw = result()
    raw.update(rest_start=None, raw_rest_start=None)
    decision = decide(raw)
    assert decision["passed"] is False
    assert decision["fields"]["rest_start"] is None


def test_reverse_period_without_duration_is_a_document_rejection():
    raw = result(rest_start="2026-11-23", rest_end="2026-11-20")
    raw.update(rest_days=None, raw_rest_days=None)
    decision = decide(raw)
    assert decision["passed"] is False
    assert "dates_valid" in decision["failed_hard_gates"]


def test_qr_elsewhere_does_not_create_authorization_on_the_letter():
    decision = decide(result(has_signature=False, has_qr_code=False),
                      {"qr_decode": {"detected": True, "decoded_text": "payment-code"}})
    assert decision["score"] == 75
    assert decision["fields"]["has_qr_code"] is False


@pytest.mark.parametrize("key,value", [("issue_date", "2027-01-10"), ("rest_start", "2027-01-10"), ("rest_days", 2)])
def test_normalized_values_must_agree_with_original_quotes(key, value):
    raw = result()
    raw[key] = value
    decision = decide(raw)
    assert decision["passed"] is False
    assert "dates_valid" in decision["failed_hard_gates"]
    assert any("kutipan" in reason for reason in decision["reasons"])


def test_model_dates_without_quotes_cannot_pass():
    raw = result()
    raw.update(raw_issue_date=None, raw_rest_start=None, raw_rest_end=None)
    assert decide(raw)["passed"] is False


def test_unsupported_quote_is_not_treated_as_date_evidence():
    raw = result()
    raw.update(raw_rest_start="1 Desember 2026", rest_start="2026-12-01")
    assert decide(raw)["passed"] is False


def test_nonstandard_indonesian_date_quotes_and_duration():
    raw = result()
    raw.update(transcribed_text=TEXT.replace("2026-11-20", "20 Nov 2026").replace("2026-11-22", "22 Nov 2026").replace("3 hari", "3 (tiga) hari"),
               raw_issue_date="20 Nov 2026", raw_rest_start="20 Nov 2026", raw_rest_end="22 Nov 2026", raw_rest_days="3 (tiga) hari",
               sick_statement="Pasien memerlukan istirahat selama 3 (tiga) hari.")
    assert decide(raw)["passed"] is True


def test_missing_quality_and_any_critical_uncertainty_block_pass():
    raw = result()
    raw.pop("image_quality")
    assert decide(raw)["passed"] is False
    decision = decide(result(uncertainties=["Tanggal mulai buram"]))
    assert decision["score"] == 77 and decision["passed"] is False
    assert "dates_valid" in decision["failed_hard_gates"]
    assert "no_uncertainties" not in decision["failed_hard_gates"]


@pytest.mark.parametrize("a,b", [("Jakarta Selatan", "Jakarta Utara"), ("Tangerang Selatan", "Tangerang"),
                                 ("Kota Tangerang", "Kabupaten Tangerang")])
def test_different_administrative_regions_do_not_match(a, b):
    assert location_matches(a, b) is False
    assert location_matches(b, a) is False


def test_abbreviations_work_without_matching_different_facility_types():
    assert location_matches("Tangsel", "Kota Tangerang Selatan")
    assert facility_similarity("RSUD Sehat Bersama", "Rumah Sakit Umum Daerah Sehat Bersama") >= 0.95
    assert facility_similarity("Klinik Pelita Sehat", "RS Pelita Sehat") == 0


def test_real_issuer_contradiction_is_blocking_even_with_score_92():
    decision = decide(result(issue_city="Bandung", transcribed_text=TEXT + "\nBandung"))
    assert decision["score"] == 88 and decision["passed"] is False
    assert "issuer_consistency" in decision["failed_hard_gates"]


def test_directory_receives_only_grounded_observations(tmp_path):
    class Provider:
        def analyze(self, images):
            return result(facility_name="Faskes yang tidak tertulis"), {}

    class Directory:
        def verify(self, fields, qr):
            assert fields["facility_name"] is None
            return {"facility_status": "unverified"}

    prepared = PreparedDocument(["synthetic"], "test", {}, 0)
    decision, _ = evaluate_prepared_document(prepared, Provider(), Directory(), detector=FakeDetector())
    assert decision["fields"]["facility_name"] is None
    assert decision["verification_signals"]["directory_lookup"]["facility_status"] == "unverified"


def test_plain_qr_name_match_is_not_doctor_authentication():
    found = LocalDoctorVerifier().verify("dr. Contoh", None, qr_text="Contoh")
    assert found["doctor_status"] == "name_in_qr"
    assert found["doctor_status"] != "verified_qr"
    assert not qr_matches_issuer({"detected": True, "decoded_text": "https://contoh.attacker.invalid", "domain": "contoh.attacker.invalid"},
                                 "Klinik Contoh Medika", None, None)


@pytest.mark.parametrize("count", [1, 2, 3, 4, 5])
def test_same_pipeline_and_ai_detector_for_every_page_count(tmp_path, count):
    class Provider:
        calls = 0
        def analyze(self, images):
            assert len(images) == 1
            self.calls += 1
            return result(), {"model_ms": 1}
    directory = EntityDirectory(Settings(independent_ocr_enabled=False, runtime=tmp_path, live_directory=False))
    provider, detector = Provider(), FakeDetector()
    decision, metrics_out = evaluate_prepared_document(PreparedDocument(["synthetic"] * count, "test", {}, 0),
                                             provider, directory, detector=detector)
    assert decision["passed"] is True and type(decision["passed"]) is bool
    assert provider.calls == count and detector.calls == 1
    assert decision["pages_checked"] == count
    assert type(metrics_out["directory_ms"]) is int and metrics_out["directory_ms"] >= 0


def test_patient_conflict_across_pages_is_blocking(tmp_path):
    class Provider:
        calls = 0
        def analyze(self, images):
            self.calls += 1
            return result(patient_name="Pasien Kedua", transcribed_text=TEXT.replace("Pasien Contoh", "Pasien Kedua")) if self.calls == 2 else result(), {}
    directory = EntityDirectory(Settings(independent_ocr_enabled=False, runtime=tmp_path))
    decision, _ = evaluate_prepared_document(PreparedDocument(["a", "b"], "test", {}, 0), Provider(), directory, detector=FakeDetector())
    assert decision["passed"] is False and "document_consistency" in decision["failed_hard_gates"]


def test_payment_qr_on_attachment_cannot_confirm_hallucinated_primary_qr(tmp_path):
    class Provider:
        calls = 0
        def analyze(self, images):
            self.calls += 1
            return result(document_type="sick_letter" if self.calls == 1 else "receipt",
                          has_signature=False, has_qr_code=True), {}
    directory = EntityDirectory(Settings(independent_ocr_enabled=False, runtime=tmp_path, live_directory=False))
    signals = {"qr_readable": {"detected": True},
               "qr_decode": {"detected": True, "decoded_text": "payment-code"},
               "per_page": [{"qr_readable": {"detected": False}}, {"qr_readable": {"detected": True}}]}
    decision, _ = evaluate_prepared_document(PreparedDocument(["letter", "receipt"], "test", signals, 0),
                                             Provider(), directory, detector=FakeDetector())
    assert decision["passed"] is False
    assert "authorization" in decision["failed_hard_gates"]
    assert decision["verification_signals"]["qr_readable"]["accepted_for_authorization"] is False


def test_ai_score_is_blocking_and_has_action_without_fabricated_localization(tmp_path):
    class Provider:
        def analyze(self, images): return result(), {}
    directory = EntityDirectory(Settings(independent_ocr_enabled=False, runtime=tmp_path))
    decision, _ = evaluate_prepared_document(PreparedDocument(["a"], "test", {}, 0), Provider(), directory, detector=FakeDetector(0.97))
    assert decision["passed"] is False and decision["score"] == 92
    assert "ai_detection" in decision["failed_hard_gates"]
    explanation = next(e for e in decision["explanation"] if e["code"] == "ai_detection")
    assert explanation["blocking"] and "berkas asli" in explanation["action"]
    assert "nama diedit" not in explanation["detail"]


@pytest.mark.parametrize("score,expected", [(.01, True), (.95, False), (.97, False)])
def test_upload_api_preserves_boolean_and_detailed_ai_explanation(tmp_path, score, expected):
    class Provider(FakeProvider):
        def analyze(self, images):
            raw = result()
            raw.update(passed=True, score=100, ai_detection_enabled=False, ai_threshold=1.0)
            return raw, {}
    app = create_app(Settings(independent_ocr_enabled=False, runtime=tmp_path), provider=Provider(), reader=FakeReader(), detector=FakeDetector(score))
    with TestClient(app) as client:
        run = upload_and_wait(client)
    assert run["state"] == "completed"
    assert run["result"]["passed"] is expected
    assert type(run["result"]["passed"]) is bool
    assert run["result"]["reasons"]
    if not expected:
        assert "ai_detection" in run["result"]["failed_hard_gates"]
        assert any(item["code"] == "ai_detection" and item["action"] for item in run["result"]["explanation"])


def test_detector_failure_is_a_processing_error_at_the_upload_boundary(tmp_path):
    class BrokenDetector(FakeDetector):
        def analyze(self, prepared):
            raise ProviderError("Detektor AI gagal memproses gambar.")
    app = create_app(Settings(independent_ocr_enabled=False, runtime=tmp_path), provider=FakeProvider(), reader=FakeReader(), detector=BrokenDetector())
    with TestClient(app) as client:
        run = upload_and_wait(client)
    assert run["state"] == "failed" and run["result"] is None


def test_detector_missing_or_corrupt_files_are_processing_errors(tmp_path):
    detector = LocalAIDetector(Settings(independent_ocr_enabled=False, runtime=tmp_path))
    with pytest.raises(ProviderError):
        detector.analyze(PreparedDocument(["a"], "test", {}, 0))
    path = tmp_path / "models/community_forensics.onnx"
    path.parent.mkdir()
    path.write_bytes(b"not a model")
    path.with_suffix(".json").write_text(json.dumps({"sha256": "incorrect"}))
    with pytest.raises(ProviderError):
        detector.analyze(PreparedDocument(["a"], "test", {}, 0))


def test_quality_precheck_blocks_severe_blur_and_retains_source_pixels():
    image = Image.new("RGB", (800, 1000), "white")
    draw = ImageDraw.Draw(image)
    for y in range(100, 900, 50):
        draw.text((80, y), "NAMA PASIEN 123456789 TANGGAL", fill="black")
    blurred = image.filter(ImageFilter.GaussianBlur(8))
    buf = io.BytesIO()
    blurred.save(buf, "PNG")
    settings = Settings(independent_ocr_enabled=False, )
    prepared = DocumentReader().read(buf.getvalue(), inspect_document(buf.getvalue(), settings))
    assert prepared.source_data == buf.getvalue()
    assert prepared.signals["quality"]["readable"] is False
    assert decide(result(), {"quality": prepared.signals["quality"]})["passed"] is False


def test_unreadable_image_never_reaches_a_model_that_could_guess_text():
    class NeverCall:
        def analyze(self, *args): raise AssertionError("Unreadable images must not reach inference")
    prepared = PreparedDocument(["synthetic"], "test", {"quality": {"readable": False, "reasons": ["Buram berat"]}}, 1)
    decision, metrics = evaluate_prepared_document(prepared, NeverCall(), None, detector=NeverCall())
    assert decision["passed"] is False and decision["fields"] == {}
    assert decision["failed_checks"] == ["image_readable"]
    assert metrics["model_called"] is False
    assert "Buram berat" in decision["reasons"][0]


def test_detector_preprocessing_has_expected_shape_and_finite_values():
    pixels = preprocess(Image.new("RGB", (700, 1000), "white"))
    assert pixels.shape == (1, 3, 384, 384) and pixels.dtype == np.float32
    assert np.isfinite(pixels).all()


def test_summary_export_removes_nested_identity_quotes_and_free_text(tmp_path):
    store = Store(tmp_path)
    store.create({"id": "MDK-TEST", "created_at": "2026-12-01", "state": "completed", "model": "qwen-38",
                  "filename": "SECRET-FILENAME.png", "note": "SECRET-NOTE", "ocr_text": "SECRET-OCR",
                  "result": json.dumps({**decide(result()), "fields": {"patient_name": "SECRET-PATIENT", "transcribed_text": "SECRET-TEXT"},
                                        "evidence": {"quote": "SECRET-QUOTE"}})})
    exported = json.dumps(store.export_summary())
    assert "SECRET-" not in exported
    assert store.export_summary()[0]["result"]["passed"] is True


def test_one_corrupt_record_does_not_break_other_records_or_get_deleted(tmp_path):
    folder = tmp_path / "records"
    folder.mkdir()
    broken = folder / "MDK-BROKEN.json"
    broken.write_text('{"id":')
    store = Store(tmp_path)
    assert store.unreadable_records == 1 and store.list() == []
    assert broken.read_text() == '{"id":'


def test_calibration_rejects_leakage_between_original_document_groups():
    rows = [{"group_id": "same-original", "ai_generated": False, "split": "calibration"},
            {"group_id": "same-original", "ai_generated": True, "split": "test"}]
    with pytest.raises(ValueError, match="Dokumen asal"):
        validate_rows(rows)


def test_threshold_is_selected_on_calibration_without_fitting_test_data():
    calibration = [{"ai_generated": False, "score": .949}, {"ai_generated": True, "score": .98}]
    threshold = choose_threshold(calibration, 0)
    assert threshold == .95
    test = [{"ai_generated": False, "score": .99}, {"ai_generated": True, "score": .7}]
    report = metrics(test, threshold)
    assert report["false_positive_rate"] == 1
    assert report["detection_rate"] == 0


@pytest.mark.parametrize("score", [float("nan"), float("inf"), -1, 2, True])
def test_invalid_detector_scores_are_processing_errors_not_boolean_rejections(score):
    with pytest.raises(ProviderError):
        decide(result(), {"ai_detection": {"enabled": True, "status": "completed", "score": score, "threshold": .95}})
