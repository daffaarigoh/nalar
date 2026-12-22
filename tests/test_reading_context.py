"""Contextual dates, handwriting notes, and a bounded reread of the same letter."""
import base64
import copy
from datetime import date

import pytest

from medika.analysis import decide
from medika.config import Settings
from medika.directory import EntityDirectory
from medika.documents import DocumentReader, inspect_document
from medika.evidence import contextual_date, ground_extraction, parse_date_quote
from medika.ocr import IndependentOCR
from medika.provider import ProviderError
from medika.verifier import evaluate_prepared_document
from test_baseline import result
from test_ocr_access import raster
from test_reliability import FakeDetector


def abbreviated_letter(start="3/9", end="4/9", issue="2026-09-03", days=2):
    raw = result(issue_date=issue, rest_start=issue, rest_end="2026-09-04", rest_days=days)
    raw["transcribed_text"] = raw["transcribed_text"].replace("Mulai: " + issue, "Mulai: " + start)
    raw["transcribed_text"] = raw["transcribed_text"].replace("Sampai: 2026-09-04", "Sampai: " + end)
    raw.update(raw_rest_start=start, raw_rest_end=end, rest_start=None, rest_end=None)
    return raw


@pytest.mark.parametrize("start,end", [("3/9", "4/9"), ("03-09", "04-09"),
                                       ("3 September", "4 September"), ("3 Sep", "4 Sep")])
def test_partial_dates_use_the_signing_year_and_explain_the_context(start, end):
    decision = decide(abbreviated_letter(start, end))
    assert decision["passed"] is True
    assert decision["fields"]["rest_start"] == "2026-09-03"
    assert decision["fields"]["rest_end"] == "2026-09-04"
    assert decision["evidence"]["rest_start"]["source"] == "contextual"
    assert decision["evidence"]["rest_start"]["context"][0]["field"] == "issue_date"
    assert "Tanggal singkat" in next(c["detail"] for c in decision["checks"] if c["code"] == "dates_valid")


def test_contextual_period_can_cross_new_year():
    decision = decide(abbreviated_letter("31/12", "2/1", "2026-12-31", 3))
    assert decision["passed"] is True
    assert decision["fields"]["rest_start"] == "2026-12-31"
    assert decision["fields"]["rest_end"] == "2027-01-02"


@pytest.mark.parametrize("raw,expected", [("3/9/26", "2026-09-03"), ("03-09-26", "2026-09-03"),
                                          ("29/2/24", "2024-02-29"), ("29/2/26", None)])
def test_two_digit_years_use_a_fixed_century_without_the_system_clock(raw, expected):
    value = parse_date_quote(raw)
    assert (value.isoformat() if value else None) == expected


def test_missing_year_never_comes_from_an_unrelated_birth_or_form_date():
    raw = abbreviated_letter()
    raw.update(issue_date=None, raw_issue_date=None)
    raw["transcribed_text"] += "\nLahir: 1995-09-03\nCetakan formulir: 2026"
    decision = decide(raw)
    assert decision["passed"] is False and decision["fields"]["rest_start"] is None


def test_conflicting_contexts_and_invalid_dates_are_not_repaired():
    assert contextual_date("3/9", [date(2026, 9, 3), date(2029, 9, 3)]) is None
    assert contextual_date("31/2", [date(2026, 2, 20)]) is None
    assert contextual_date("3/9 dan 4/9", [date(2026, 9, 3)]) is None
    assert contextual_date("31/2/2026", [date(2026, 2, 20)]) is None


@pytest.mark.parametrize("notes", [
    {"uncertainties": ["Nama dokter pada tanda tangan tidak terbaca jelas", "Diagnosis sulit dibaca"]},
    {"reading_notes": [{"field": "doctor_name", "reason": "unclear_handwriting", "detail": "Nama dokter kurang jelas"},
                       {"field": "diagnosis", "reason": "unclear_handwriting", "detail": "Diagnosis kurang jelas"}]},
])
def test_doctor_handwriting_and_diagnosis_do_not_block_a_letter_with_a_readable_facility(notes):
    decision = decide(result(**notes))
    assert decision["passed"] is True and decision["score"] == 86
    assert decision["fields"]["doctor_name"] is None
    assert "no_uncertainties" not in decision["failed_hard_gates"]


def test_unclear_patient_is_explained_on_patient_criterion_without_a_generic_block():
    decision = decide(result(uncertainties=["Bagian akhir nama pasien kurang jelas", "Nama dokter kurang jelas"]))
    assert decision["passed"] is False
    assert "patient_name" in decision["failed_hard_gates"]
    assert "no_uncertainties" not in decision["failed_hard_gates"]
    assert "nama pasien" in decision["decision_summary"].casefold()


def test_missing_year_note_is_resolved_by_document_context():
    raw = abbreviated_letter()
    raw["reading_notes"] = [{"field": "rest_start", "reason": "missing_year", "detail": "Tahun tidak ditulis pada 3/9"}]
    decision = decide(raw)
    assert decision["passed"] is True
    assert len(decision["verification_signals"]["reading_assessment"]["resolved"]) == 1


def test_missing_city_and_administrative_fields_are_valid_reading_notes():
    absent = ("facility_city", "issue_city", "letter_number", "sip_number")
    text = (result()["transcribed_text"].replace("Jl. Sehat No. 10, Tangerang Selatan\n", "")
            .replace("Tangerang Selatan, ", "").replace("No. 012/SKS/XI/2026\n", "")
            .replace("SIP: 123/SIP/2026\n", ""))
    notes = [{"field": field, "reason": "not_present", "detail": "Tidak tercantum pada surat."} for field in absent]
    raw = result(transcribed_text=text, facility_address=None, reading_notes=notes, **dict.fromkeys(absent))

    decision = decide(raw)

    assert all(decision["fields"][field] is None for field in absent)
    reading = decision["verification_signals"]["reading_assessment"]
    assert reading["supporting"] == notes
    assert not reading["blocking"]


def test_ocr_can_support_a_short_date_with_the_same_year_context():
    raw = abbreviated_letter()
    clean, evidence, _ = ground_extraction(raw)
    data = raster()
    prepared = DocumentReader().read(data, inspect_document(data, Settings()))

    class Engine:
        def __call__(self, image):
            return [([[20, 20+i*75], [550, 20+i*75], [550, 55+i*75], [20, 55+i*75]], text, .99)
                    for i, text in enumerate(("Nama: Pasien Contoh", "Tgl. Surat: 3 September 2026", "Mulai: 3/9", "Sampai: 4/9"))], []

    ocr = IndependentOCR(Settings(), engine=Engine()).crosscheck(prepared, clean, evidence, [1])
    assert ocr["fields"]["rest_start"]["status"] == "supported"
    assert ocr["fields"]["rest_end"]["status"] == "supported"


class RereadingProvider:
    def __init__(self, after=None, error=False):
        self.calls = 0
        self.after = after or result()
        self.error = error

    def analyze(self, images):
        return result(uncertainties=["Bagian akhir nama pasien kurang jelas"]), {"model_ms": 1, "pages_sent": 1}

    def reread(self, images, fields):
        self.calls += 1
        assert fields == ["patient_name"]
        assert 2 <= len(images) <= 3
        assert all(base64.b64decode(uri.split(",", 1)[1]).startswith(b"\xff\xd8") for uri in images)
        if self.error:
            raise ProviderError("Layanan pembacaan ulang tidak tersedia")
        return copy.deepcopy(self.after), {"model_ms": 2, "pages_sent": len(images)}


def evaluate(provider, tmp_path):
    settings = Settings(runtime=tmp_path, independent_ocr_enabled=False, ai_detection_enabled=False)
    data = raster()
    prepared = DocumentReader().read(data, inspect_document(data, settings))
    return evaluate_prepared_document(prepared, provider, EntityDirectory(settings), detector=FakeDetector())


def test_one_targeted_reread_can_resolve_patient_handwriting(tmp_path):
    provider = RereadingProvider()
    decision, metrics = evaluate(provider, tmp_path)
    assert decision["passed"] is True and provider.calls == 1
    assert metrics["reading_retry_calls"] == 1
    assert decision["verification_signals"]["reading_retry"]["attempted"] is True
    assert decision["pages_checked"] == 1


def test_unresolved_patient_remains_a_specific_failure_after_one_reread(tmp_path):
    provider = RereadingProvider(result(uncertainties=["Nama pasien masih kurang jelas"]))
    decision, _ = evaluate(provider, tmp_path)
    assert decision["passed"] is False and provider.calls == 1
    assert "patient_name" in decision["failed_hard_gates"]


def test_network_failure_during_reread_is_separate_from_a_letter_verdict(tmp_path):
    with pytest.raises(ProviderError, match="pembacaan ulang"):
        evaluate(RereadingProvider(error=True), tmp_path)


def test_reread_cannot_silently_change_an_already_clear_date(tmp_path):
    decision, _ = evaluate(RereadingProvider(result(rest_days=2)), tmp_path)
    assert decision["passed"] is False
    assert "document_consistency" in decision["failed_hard_gates"]


def test_crop_focused_reread_preserves_an_already_clear_date(tmp_path):
    after = result()
    after.update(raw_issue_date=None, issue_date=None)
    after["transcribed_text"] = after["transcribed_text"].replace("Tangerang Selatan, 2026-11-20", "")
    decision, _ = evaluate(RereadingProvider(after), tmp_path)
    assert decision["passed"] is True
    assert decision["fields"]["issue_date"] == "2026-11-20"
