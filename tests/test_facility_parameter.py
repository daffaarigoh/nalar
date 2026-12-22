"""Independent scoring and explanations for internal consistency and map results."""
import pytest

from medika.analysis import decide
from test_baseline import result


def lookup(state="matched_live", **updates):
    data = {"facility_status": state, "lookup_enabled": True,
            "lookup_provider": "google_places_live",
            "lookup_attempts": [{"provider": "google_places_live", "status": "completed", "candidate_count": 1}],
            "matched_record": {"official_name": "Klinik Contoh Medika", "city": "Tangerang Selatan",
                               "province": "Banten", "source": "google_places_live"},
            "doctor_lookup_status": "matched_at_facility",
            "doctor_lookup_enabled": True,
            "doctor_lookup_provider": "web_search_live",
            "doctor_matched_record": {"doctor_name": "dr. Contoh Medika", "facility_name": "Klinik Contoh Medika",
                                      "matched_title": "dr. Contoh Medika - Klinik Contoh Medika", "source_url": "https://clinic.example.org/dokter/contoh", "evidence_level": "official_page", "page_status": "read", "location_status": "matched",
                                      "source": "web_search_live"}}
    data.update(updates)
    return data


def checks(decision):
    return {item["code"]: item for item in decision["checks"]}


def test_not_found_is_visible_and_gets_no_search_credit_even_when_letter_is_consistent():
    external = lookup("unverified", matched_record=None)
    decision = decide(result(), {"directory_lookup": external})
    parameters = checks(decision)
    assert decision["passed"] is True and decision["score"] == 96
    assert parameters["issuer_consistency"]["points"] == 4
    assert "Google" not in parameters["issuer_consistency"]["detail"]
    assert parameters["facility_lookup"]["points"] == 0
    assert parameters["facility_lookup"]["status"] == "fail"
    assert parameters["facility_lookup"]["assessment"] == "Tidak ditemukan"
    assert parameters["facility_lookup"]["hard_fail"] is False


def test_full_score_requires_both_internal_consistency_and_search_match():
    decision = decide(result(), {"directory_lookup": lookup()})
    parameters = checks(decision)
    assert decision["score"] == 100 and decision["passed"] is True
    assert parameters["issuer_consistency"]["points"] == parameters["facility_lookup"]["points"] == 4
    assert sum(c["max_points"] for c in decision["checks"] if c["kind"] == "weighted") == 100
    explanation = next(e for e in decision["explanation"] if e["code"] == "facility_lookup")
    assert explanation["lookup"]["lookup_provider"] == "google_places_live"


def test_google_match_does_not_fill_missing_internal_comparisons():
    raw = result(stamp_text=None, issue_city=None, facility_city=None, facility_address=None)
    decision = decide(raw, {"directory_lookup": lookup()})
    parameters = checks(decision)
    assert parameters["issuer_consistency"]["points"] == 0
    assert parameters["facility_lookup"]["points"] == 4


def test_real_internal_contradiction_is_not_repaired_by_google_match():
    raw = result(stamp_text="RS Rekaan Berbeda")
    raw["transcribed_text"] += "\nRS Rekaan Berbeda"
    decision = decide(raw, {"directory_lookup": lookup()})
    assert decision["passed"] is False
    assert "issuer_consistency" in decision["failed_hard_gates"]
    assert checks(decision)["facility_lookup"]["points"] == 4


@pytest.mark.parametrize("state,points,status,assessment", [
    ("matched_live", 4, "pass", "Ditemukan"),
    ("matched_region", 3, "partial", "Wilayah umum cocok"),
    ("matched_name_only", 2, "partial", "Nama cocok"),
    ("reference_conflict", 0, "fail", "Lokasi berbeda"),
    ("lookup_error", 0, "partial", "Layanan terganggu"),
    ("quota_exceeded", 0, "partial", "Kuota tercapai"),
    ("out_of_scope", 0, "partial", "Di luar cakupan"),
])
def test_lookup_states_have_distinct_explanations(state, points, status, assessment):
    decision = decide(result(), {"directory_lookup": lookup(state)})
    parameters = checks(decision)
    assert parameters["issuer_consistency"]["points"] == 4
    external = parameters["facility_lookup"]
    assert (external["points"], external["status"], external["assessment"]) == (points, status, assessment)
    assert not external["hard_fail"]
    if state in {"lookup_error", "quota_exceeded"}:
        assert "tidak ditemukan" not in external["detail"].casefold()


@pytest.mark.parametrize("external,assessment", [({}, "Belum diperiksa"),
    ({"facility_status": "unverified", "lookup_enabled": False}, "Tidak dijalankan")])
def test_search_not_performed_does_not_claim_that_google_found_nothing(external, assessment):
    parameter = checks(decide(result(), {"directory_lookup": external}))["facility_lookup"]
    assert parameter["assessment"] == assessment
    assert parameter["points"] == 0 and parameter["status"] == "partial"


def test_malformed_match_is_a_search_error_not_not_found():
    parameter = checks(decide(result(), {"directory_lookup": lookup(matched_record=[])}))["facility_lookup"]
    assert parameter["assessment"] == "Layanan terganggu"
    assert parameter["lookup_status"] == "lookup_error"
