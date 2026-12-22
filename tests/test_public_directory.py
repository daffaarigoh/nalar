from datetime import timedelta

import pytest

from medika.config import Settings
from medika.directory import EntityDirectory
from medika.doctors import doctor_assessment
from medika.public_directory import PublicDirectory

NAME = "Klinik Melati"
FULL = "Klinik Melati Depok"
DOCTOR = "dr. Rina Sari"
URL = "https://clinic.example.org/jadwal-dokter"
FIELDS = {"doctor_name": DOCTOR, "facility_name": NAME, "facility_city": "Depok"}
PLACE = {"official_name": FULL, "city": "Depok", "address": "Depok"}


def setup_directory(tmp_path, monkeypatch, places=None, error=None):
    directory = EntityDirectory(Settings(runtime=tmp_path, live_directory=True, directory_fallback="none",
        web_search_base_url="https://search.example.org", doctor_official_sources={"clinic.example.org": (NAME,)}))
    adapter = directory.web_search_adapter
    calls = []
    monkeypatch.setattr(adapter, "lookup", lambda *args: (places if places is not None else [PLACE], None))
    def search(query, **kwargs):
        calls.append(query)
        if FULL in query:
            return ([], error) if error else ([{"url": URL, "title": "Jadwal Dokter", "snippet": DOCTOR}], None)
        return [], None
    monkeypatch.setattr(adapter, "_fetch_search_results", search)
    monkeypatch.setattr(adapter, "page_reader", lambda *a, **k: {
        "url": URL, "status": "read", "title": "Jadwal Dokter",
        "text": f"{DOCTOR}\nJadwal praktik di {FULL}."})
    return directory, calls


def test_retry_then_reuse_across_restart(tmp_path, monkeypatch):
    directory, calls = setup_directory(tmp_path, monkeypatch)
    result = directory.verify({**FIELDS, "patient_name": "PRIVATE_MARKER"})
    assert result["doctor_lookup_status"] == "matched_at_facility"
    assert [q for q in calls if FULL in q] == ["dr rina sari Klinik Melati Depok"]
    assert any(a["phase"] == "confirmed_facility" for a in result["doctor_lookup_attempts"])
    assert b"PRIVATE_MARKER" not in PublicDirectory(tmp_path).path.read_bytes()
    other, calls = setup_directory(tmp_path, monkeypatch)
    cached = other.verify(FIELDS)
    assert not calls and cached["doctor_lookup_provider"] == "public_directory"
    assert cached["doctor_checked_at"] == result["doctor_checked_at"]
    assert "salinan" in doctor_assessment(cached, DOCTOR, NAME)["detail"]


@pytest.mark.parametrize("change", [{"doctor_name": "dr. Sinta Laras"}, {"facility_city": "Bogor"},
                                   {"facility_name": "Klinik Melati Barat"}])
def test_cache_rechecks_identity(tmp_path, monkeypatch, change):
    directory, calls = setup_directory(tmp_path, monkeypatch)
    directory.verify(FIELDS)
    calls.clear()
    result = directory.verify({**FIELDS, **change})
    assert calls and result["doctor_lookup_status"] != "matched_at_facility"


@pytest.mark.parametrize("reason", ["expired", "revoked", "broken"])
def test_unusable_index_falls_back(tmp_path, monkeypatch, reason):
    directory, calls = setup_directory(tmp_path, monkeypatch)
    directory.verify(FIELDS)
    calls.clear()
    adapter = directory.web_search_adapter
    if reason == "expired":
        adapter.references.lifetime = timedelta(0)
    elif reason == "revoked":
        adapter.official_sources.clear()
    else:
        adapter.references.path.write_bytes(b"not sqlite")
    result = directory.verify(FIELDS)
    assert calls and result["doctor_lookup_provider"] == "web_search_live"
    assert (result["doctor_lookup_status"] == "matched_at_facility") == (reason != "revoked")


@pytest.mark.parametrize("places", [[PLACE, {**PLACE, "address": "Jalan Lain Depok"}],
                                    [{**PLACE, "city": "Bogor", "address": "Bogor"}]])
def test_no_retry_for_ambiguous_or_conflicting_location(tmp_path, monkeypatch, places):
    directory, calls = setup_directory(tmp_path, monkeypatch, places)
    directory.verify(FIELDS)
    assert not any(FULL in query for query in calls)


def test_retry_failure_is_not_missing_evidence(tmp_path, monkeypatch):
    directory, calls = setup_directory(tmp_path, monkeypatch, error="schema_error")
    result = directory.verify(FIELDS)
    assert result["doctor_lookup_status"] == "lookup_error"
    assert result["doctor_search_incomplete"]
    assert not PublicDirectory(tmp_path).path.exists()


def test_retry_error_preserves_first_evidence(tmp_path, monkeypatch):
    directory, _ = setup_directory(tmp_path, monkeypatch)
    adapter = directory.web_search_adapter
    def search(query, **kwargs):
        if FULL in query:
            return [], "upstream_error"
        return [{"title": DOCTOR, "snippet": f"Jadwal praktik di {NAME}",
                 "url": "https://listing.example.org/profil"}], None
    monkeypatch.setattr(adapter, "_fetch_search_results", search)
    result = directory.verify(FIELDS)
    assert result["doctor_lookup_status"] == "affiliation_indication"
    assert result["doctor_matched_record"]["source_domain"] == "listing.example.org"
    assert result["doctor_search_incomplete"]


def test_first_error_does_not_trigger_retry(tmp_path, monkeypatch):
    directory, calls = setup_directory(tmp_path, monkeypatch)
    def search(query, **kwargs):
        calls.append(query)
        return [], "quota_exceeded"
    monkeypatch.setattr(directory.web_search_adapter, "_fetch_search_results", search)
    result = directory.verify(FIELDS)
    assert len(calls) == 1
    assert result["doctor_lookup_status"] == "quota_exceeded"
