"""Verify less model work and overlapping jobs without fragile timing thresholds."""
import base64
import io
from threading import Event

import pytest
from PIL import Image

from medika.analysis import decide
from medika.config import Settings
from medika.directory import EntityDirectory
from medika.documents import DocumentReader, inspect_document
from medika.evidence import ground_extraction
from medika.provider import ProviderError, _extracted_response_format
from medika.reading import ReadingPatch, apply_reading_patch, reading_views, retry_fields
from medika.verifier import evaluate_prepared_document
from test_baseline import result
from test_ocr_access import raster
from test_reliability import FakeDetector


def prepared_document():
    data = raster()
    return DocumentReader().read(data, inspect_document(data, Settings()))


def patch(field="patient_name", quote="Pasien Contoh", status="readable"):
    return {"transcribed_text": "Nama: " + (quote or ""),
            "readings": [{"field": field, "status": status, "quote": quote, "detail": ""}],
            "image_quality": None, "has_signature": None, "has_qr_code": None, "has_stamp": None}


@pytest.mark.parametrize("field", ["patient_name", "issue_date", "rest_start", "rest_end", "rest_days", "sick_statement"])
def test_absent_field_alone_never_causes_a_second_model_call(field):
    raw = result()
    raw[field] = None
    if field.startswith("rest_") or field == "issue_date":
        raw["raw_" + field] = None
    raw["reading_notes"] = [{"field": field, "reason": "not_present", "detail": "Tidak tercantum"}]
    clean, evidence, _ = ground_extraction(raw)
    assert retry_fields(raw, clean, evidence) == []


def test_critical_ambiguity_still_gets_one_small_reread_and_preserves_context(tmp_path):
    class Provider:
        calls = 0

        def analyze(self, images):
            return result(uncertainties=["Nama pasien kurang jelas"]), {"model_ms": 20}

        def reread_fields(self, images, fields, *, context):
            self.calls += 1
            assert fields == ["patient_name"]
            assert len(images) == 2
            assert "patient_name" not in context and context["raw_issue_date"] == "2026-11-20"
            for index, uri in enumerate(images):
                with Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1]))) as image:
                    assert max(image.size) <= (900 if index == 0 else 1600)
            return patch(), {"model_ms": 5}

    provider = Provider()
    directory = EntityDirectory(Settings(runtime=tmp_path, independent_ocr_enabled=False))
    decision, metrics = evaluate_prepared_document(prepared_document(), provider, directory, detector=FakeDetector())
    assert decision["passed"] is True and provider.calls == 1
    assert metrics["first_read_model_ms"] == 20 and metrics["reread_model_ms"] == 5
    assert metrics["reading_retry_calls"] == 1
    assert decision["verification_signals"]["reading_retry"]["pages"][0]["mode"] == "targeted_patch"


def test_patch_changes_only_requested_fields_and_does_not_reextract_letter():
    raw = result(uncertainties=["Nama pasien kurang jelas"])
    corrected = apply_reading_patch(raw, ReadingPatch.model_validate(patch()), ["patient_name"])
    for field in ("issue_date", "raw_issue_date", "doctor_name", "facility_name", "has_signature"):
        assert corrected[field] == raw[field]
    assert decide(corrected)["passed"] is True


@pytest.mark.parametrize("changed", ["scope", "quote", "missing", "duplicate"])
def test_bad_patch_is_a_processing_error_never_a_false_letter_verdict(changed):
    output = patch()
    if changed == "scope":
        output["readings"][0]["field"] = "issue_date"
    elif changed == "quote":
        output["readings"][0]["quote"] = "Nama Yang Tidak Dibaca"
    elif changed == "missing":
        output["readings"] = []
    else:
        output["readings"] *= 2
    with pytest.raises(ProviderError):
        apply_reading_patch(result(), ReadingPatch.model_validate(output), ["patient_name"])


def test_patch_can_report_absence_without_another_retry():
    raw = result(uncertainties=["Nama pasien kurang jelas"])
    corrected = apply_reading_patch(raw, ReadingPatch.model_validate(patch(quote=None, status="absent")), ["patient_name"])
    clean, evidence, _ = ground_extraction(corrected)
    assert retry_fields(corrected, clean, evidence) == []
    assert decide(corrected)["passed"] is False


def test_short_date_patch_keeps_server_year_resolution():
    raw = result(issue_date="2026-09-03", rest_start="2026-09-03", rest_end="2026-09-04", rest_days=2)
    output = patch("rest_start", "3/9")
    output["transcribed_text"] = "Mulai: 3/9"
    corrected = apply_reading_patch(raw, ReadingPatch.model_validate(output), ["rest_start"])
    decision = decide(corrected)
    assert decision["passed"] is True and decision["fields"]["rest_start"] == "2026-09-03"


def test_local_jobs_start_before_model_finishes_and_map_can_finish_during_reread(tmp_path):
    ai_started, ocr_started, model_started, map_done = Event(), Event(), Event(), Event()

    class Detector:
        def analyze(self, prepared):
            ai_started.set()
            assert model_started.wait(3)
            return FakeDetector().analyze(prepared)

    class OCR:
        def extract(self, prepared):
            ocr_started.set()
            assert model_started.wait(3)
            return {"status": "completed", "entries": [], "elapsed_ms": 5}

        def compare(self, extraction, fields, provenance, pages):
            assert pages == [1]
            return {"enabled": True, "status": "completed", "fields": {}}

    class Directory:
        settings = Settings(runtime=tmp_path)

        def verify(self, fields, qr):
            map_done.set()
            return {"facility_status": "unverified"}

    class Provider:
        def analyze(self, images):
            assert ai_started.wait(3) and ocr_started.wait(3)
            model_started.set()
            return result(uncertainties=["Nama pasien kurang jelas"]), {"model_ms": 1}

        def reread_fields(self, images, fields, *, context):
            assert map_done.wait(3)
            return patch(), {"model_ms": 1}

    decision, metrics = evaluate_prepared_document(prepared_document(), Provider(), Directory(), detector=Detector(), ocr=OCR())
    assert decision["passed"] is True
    assert metrics["local_work_overlapped"] and metrics["directory_early_started"]


def test_first_read_schema_does_not_ask_model_to_write_a_summary():
    schema = _extracted_response_format()["json_schema"]["schema"]
    assert "summary" not in schema["properties"]
    assert "summary" not in schema["required"]
