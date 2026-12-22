import pytest

from medika.analysis import decide
from medika.doctor_identity import public_signal, search_identity
from medika.doctors import doctor_assessment
from test_baseline import TEXT, result

NAME = "dr. Rina Sari"
FACILITY = "Klinik Melati"
TOKENS = ["rina", "sari"]


@pytest.mark.parametrize("title,host,expected", [
    ("Rina Sari, S.Ked.", "pddikti.kemdiktisaintek.go.id", "medical_education"),
    ("Rina Sari - Pendidikan Dokter Gigi", "kampus.ac.id", "medical_education"),
    ("Rina Sari | Medical Student", "id.linkedin.com", "medical_education"),
    ("Rina Sari, S.Ked.", "linkedin.com.example.org", "name_only"),
    ("Rina Sari, Sarjana Farmasi", "kampus.ac.id", "name_only"),
    ("Rina Sari, S.Kep.", "kampus.ac.id", "name_only"),
    ("Dr. Rina Sari, M.T.", "kampus.ac.id", "name_only"),
    ("Rina Sari - Rumah Sakit Contoh", "example.org", "name_only"),
    ("drg. Rina Sari", "example.org", "doctor_found_unlinked"),
    ("Rina Sari adalah dokter umum", "example.org", "doctor_found_unlinked"),
    ("Rina Sarianto, S.Ked.", "kampus.ac.id", None),
    ("Rina", "kampus.ac.id", None),
])
def test_public_signal(title, host, expected):
    assert public_signal(TOKENS, title, "Sari, S.Ked.", "https://" + host + "/") == expected


@pytest.mark.parametrize("state,grade", [
    ("matched_at_facility", 100), ("affiliation_indication", 75), ("doctor_found_unlinked", 75),
    ("medical_education", 50), ("name_only", 25), ("not_found", 0),
    ("lookup_error", None), ("quota_exceeded", None), ("identity_uncertain", None),
])
def test_grade_api_and_normalization(state, grade):
    record = {"matched_title": NAME, "location_status": "matched", "facility_matched": True,
              "page_status": "read", "source_url": "https://clinic.example.org/", "evidence_level": "official_page"}
    lookup = {"doctor_lookup_status": state, "doctor_matched_record": record, "doctor_lookup_enabled": True}
    decision = decide(result(), {"directory_lookup": lookup})
    check = next(c for c in decision["checks"] if c["code"] == "doctor_lookup")
    assert check["confidence"] == grade
    assert decision["verification_signals"]["directory_lookup"]["doctor_confidence"] == grade
    assert check["points"] == (None if grade is None else grade // 25)
    assert decision["score"] == (round(92 * 100 / 96, 2) if grade is None else 92 + grade // 25)
    assert decision["authenticity"] == "not_verified"
    assert not check["hard_fail"]


def test_education_survives_second_timeout(monkeypatch):
    from medika.directory import WebSearchAdapter
    adapter = WebSearchAdapter("https://search.example.org")
    calls = []
    def search(query, **kwargs):
        calls.append(query)
        if len(calls) == 1:
            return [{"title": "Rina Sari - Pendidikan Dokter", "url": "https://kampus.ac.id/profile"}], None
        return [], "read_timeout"
    monkeypatch.setattr(adapter, "_fetch_search_results", search)
    found = search_identity(adapter, TOKENS, {"status": "not_found"})
    assert found["status"] == "medical_education" and found["search_incomplete"]
    assert calls[-1] == '"rina sari"'
    assert all(site in calls[0] for site in ("linkedin.com", "pddikti.", "ac.id"))


def test_incomplete_search_cannot_receive_zero():
    assessment = doctor_assessment({"doctor_lookup_status": "not_found", "doctor_search_incomplete": True},
                                   NAME, FACILITY)
    assert assessment["confidence"] is None


def test_medical_training_is_not_a_professional_title():
    assert public_signal(TOKENS, "Pendidikan Dokter Rina Sari", "", "https://kampus.ac.id/") == "medical_education"


@pytest.mark.parametrize("conflict", [{"specialty_status": "conflict"}, {"facility_matched": False},
                                      {"source_stale": True}, {"location_status": "conflict"}])
def test_conflicting_official_record_never_gets_full_credit(conflict):
    record = {"matched_title": NAME, "location_status": "matched", "facility_matched": True,
              "page_status": "read", "source_url": "https://clinic.example.org/", "evidence_level": "official_page",
              **conflict}
    verdict = doctor_assessment({"doctor_lookup_status": "matched_at_facility", "doctor_matched_record": record},
                                NAME, FACILITY)
    assert verdict["confidence"] < 100 and verdict["status"] != "pass"


@pytest.mark.parametrize("title,expected", [
    ("Rina Sari · Koas", "medical_education"),
    ("Dokter Muda Rina Sari", "medical_education"),
    ("Rina Sari, mahasiswa profesi dokter", "medical_education"),
    ("Dokter Rina Sari", "doctor_found_unlinked"),
    ("DRG. Rina Sari", "doctor_found_unlinked"),
    ("Dr. Rina Sari, dosen hukum", "name_only"),
])
def test_training_and_profession_are_distinct(title, expected):
    assert public_signal(TOKENS, title, "", "https://kampus.ac.id/profil") == expected


@pytest.mark.parametrize("items,error,grade", [
    ([{"title": "Rina Sari", "url": "https://www.google.com/goto?url=opaque"}], None, 25),
    ([{"title": "Rina Sari", "url": "https://www.google.com/goto?url=opaque"}], "read_timeout", 25),
    ([{"title": "Rina Sari", "snippet": "Klinik Melati"},
      {"title": "Rina Sari, S.Ked", "url": "https://kampus.ac.id/profil"}], None, 50),
    ([{"title": "Rina Sari", "snippet": "Klinik Melati"},
      {"title": "dr. Rina Sari", "snippet": "Dokter umum di Klinik Cemara"}], None, 75),
    ([{"title": "Rina Sari", "snippet": "Profil Klinik Melati"},
      {"title": "dr. Rina Sari", "snippet": "Jadwal praktik di Klinik Melati"}], None, 75),
    ([{"title": "Rina Sari", "snippet": "Dokter lain dr. Sinta Wati"}], None, 25),
    ([], None, 0),
    ([], "quota_exceeded", None),
    ([], "read_timeout", None),
])
def test_search_to_report_uses_best_individual_result(tmp_path, monkeypatch, items, error, grade):
    from medika.config import Settings
    from medika.directory import EntityDirectory, WebSearchAdapter
    adapter = WebSearchAdapter("https://search.example.org", official_sources={},
                               url_resolver=lambda *a, **k: None)
    directory = EntityDirectory(Settings(runtime=tmp_path, live_directory=True, directory_fallback="none"),
                                web_search_adapter=adapter)
    queries = []

    def search(query, **kwargs):
        queries.append(query)
        if len(queries) == 1:
            return list(items), None
        return [], error

    monkeypatch.setattr(adapter, "_fetch_search_results", search)
    monkeypatch.setattr(adapter, "lookup", lambda *args, **kwargs: ([], None))
    try:
        verdict = directory.verify({"doctor_name": NAME, "facility_name": FACILITY,
                                    "patient_name": "PRIVATE_MARKER", "diagnosis": "PRIVATE_MARKER"},
                                   provider="web_search")
    finally:
        directory.close()
    assert queries and all("PRIVATE_MARKER" not in query for query in queries)
    text = TEXT.replace("dr. Contoh", NAME).replace("Klinik Contoh Medika", FACILITY)
    decision = decide(result(doctor_name=NAME, facility_name=FACILITY, stamp_text=FACILITY,
                             transcribed_text=text), {"directory_lookup": verdict})
    check = next(c for c in decision["checks"] if c["code"] == "doctor_lookup")
    assert check["confidence"] == grade and check["status"] == "partial" and not check["hard_fail"]
    assert check["excluded"] == (grade is None)
    assert decision["verification_signals"]["directory_lookup"]["doctor_confidence"] == grade
    if grade:
        best = verdict["doctor_matched_record"]
        assert best["status"] == verdict["doctor_lookup_status"]
        assert best == verdict["doctor_evidence"][0]
        assert "opaque" not in (best["source_url"] or "")
    if grade == 75:
        assert all(not query.startswith('"') for query in queries)
    if grade == 25 and error:
        assert verdict["doctor_search_incomplete"]


@pytest.mark.parametrize("state", ["unverified", "insufficient_name"])
def test_search_not_started_has_no_percentage(state):
    check = doctor_assessment({"doctor_lookup_status": state, "doctor_lookup_enabled": True}, NAME, FACILITY)
    assert check["confidence"] is None and check["assessment"] != "Belum ditemukan di web"
