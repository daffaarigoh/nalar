"""Queue deadlines and direct branch schedules, with no network access."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from medika.directory import WebSearchAdapter, _branch_roster_matches
from medika.doctor_sources import BRANCH_ROSTERS, _PageText
from medika.doctors import doctor_assessment


def test_queue_deadline_does_not_launch_another_request(monkeypatch):
    adapter = WebSearchAdapter("https://search.example.org")
    entered, release = Event(), Event()
    calls = []

    def request(q, **kwargs):
        calls.append(q)
        entered.set()
        assert release.wait(2)
        return [], None

    monkeypatch.setattr(adapter, "_fetch_search_results", request)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(adapter._queued_search, "one", user_agent="test", budget=5, read_cap=3)
        try:
            assert entered.wait(1)
            assert adapter._queued_search("two", user_agent="test", budget=0.02, read_cap=1)[:2] == ([], "queue_timeout")
            assert calls == ["one"]
        finally:
            release.set()
        assert first.result()[:2] == ([], None)
    assert adapter._queued_search("three", user_agent="test", budget=5, read_cap=3)[:2] == ([], None)
    assert calls == ["one", "three"]


def test_queue_timeout_stays_separate_from_not_found(monkeypatch):
    adapter = WebSearchAdapter("https://search.example.org", official_sources={})
    monkeypatch.setattr(adapter, "_fetch_search_results", lambda *a, **kw: ([], "queue_timeout"))
    result, note = adapter.lookup_doctor("dr. Rina Sari", "Klinik Melati", "Depok")
    assert note == "upstream_error" and result["status"] == "lookup_error"
    assert result["attempts"][0]["status"] == "queue_timeout"
    assert len(result["attempts"]) == 1
    assert adapter.lookup("Klinik Melati", "Depok") == ([], "upstream_error")


def test_small_remaining_budget_skips_followup(monkeypatch):
    adapter = WebSearchAdapter("https://search.example.org", official_sources={}, timeout=3)
    calls = []
    def fetch(query, **kw):
        calls.append(query)
        return [], None
    monkeypatch.setattr(adapter, "_fetch_search_results", fetch)
    result, note = adapter.lookup_doctor("dr. Rina Sari", "Klinik Melati", "Depok")
    assert len(calls) == 1
    assert result["attempts"][-1]["status"] == "budget_exhausted"
    assert result["search_incomplete"] and note == "upstream_error"


@pytest.mark.parametrize("host", list(BRANCH_ROSTERS))
def test_branch_routes_do_not_follow_brand_only_or_wrong_city(host):
    name, city, _ = BRANCH_ROSTERS[host]
    assert _branch_roster_matches(host, name, city)
    assert not _branch_roster_matches(host, name, None)
    assert not _branch_roster_matches(host, name, "Kota Lain")
    assert not _branch_roster_matches(host, name + " Barat", city)
    assert not _branch_roster_matches(host, name.split()[0], city)


@pytest.mark.parametrize("section,doctor,city,expected", [
    ("Dokter Umum & Dokter Gigi", "dr. Rina Sari", "Kabupaten Karimun", True),
    ("Dokter Umum & Dokter Gigi", "dr. Rina Sari", "Jakarta Utara", False),
    ("Dokter Umum", "dr. Rina Susanti", "Kabupaten Karimun", False),
    ("Mantan Dokter", "dr. Rina Sari", "Kabupaten Karimun", False),
    ("Dokter Umum</h2><h2>Alumni", "dr. Rina Sari", "Kabupaten Karimun", False),
])
def test_scoped_roster_headings(monkeypatch, section, doctor, city, expected):
    host = "klinikmediccentre.com"
    name, _, route = BRANCH_ROSTERS[host]
    opened, searches = [], []
    def read(url, **kwargs):
        opened.append(url)
        parser = _PageText()
        parser.feed(f"<title>{name}</title><article><h2>{section}</h2><h3>dr. Rina Sari</h3>"
                    "<h3>dr. Sinta Putri</h3></article>")
        return {"url": url, "status": "read", "text": parser.text(), **parser.evidence()}
    def search(q, **kwargs):
        searches.append(q)
        return [], None
    adapter = WebSearchAdapter("https://search.example.org", page_reader=read)
    monkeypatch.setattr(adapter, "_fetch_search_results", search)
    result, _ = adapter.lookup_doctor(doctor, name, city)
    assert (result["status"] == "matched_at_facility") is expected
    if expected:
        assert not searches
        assert opened == [f"https://{host}{route}"]
        assert result["matched_record"]["matched_snippet"] == doctor
        assert result["matched_record"]["evidence_structure"] == "doctor_heading"
        assessment = doctor_assessment({"doctor_lookup_status": result["status"],
                                        "doctor_matched_record": result["matched_record"]}, doctor, name)
        assert "daftar dokter" in assessment["detail"]
    elif city == "Jakarta Utara":
        assert not opened


@pytest.mark.parametrize("paths", ['["//other.example.org/"]', '["/../private"]', '["/jadwal?name=x"]',
                                  '["/a","/b","/c"]', '["https://other.example.org"]', '["/a%2fb"]'])
def test_server_schedule_configuration_rejects_unsafe_paths(paths):
    from medika.doctor_sources import official_rosters_from_env
    with pytest.raises(ValueError):
        official_rosters_from_env('{"clinic.example.org":' + paths + '}', {"clinic.example.org": ("Klinik Contoh",)})


def test_server_schedule_configuration_requires_registered_host(monkeypatch):
    from medika.config import Settings
    from medika.directory import EntityDirectory
    monkeypatch.setenv("MEDIKA_DOCTOR_OFFICIAL_ROSTERS", '{"clinic.example.org":["/jadwal"]}')
    monkeypatch.setenv("MEDIKA_DOCTOR_OFFICIAL_SOURCES", "{}")
    with pytest.raises(ValueError):
        Settings.load()
    monkeypatch.setenv("MEDIKA_DOCTOR_OFFICIAL_SOURCES", '{"clinic.example.org":["Klinik Contoh"]}')
    directory = EntityDirectory(Settings.load())
    assert directory.web_search_adapter.official_rosters["clinic.example.org"] == ("/jadwal",)
    directory.close()


def test_queue_wait_uses_total_budget_without_shortening_read_cap(monkeypatch):
    from medika import directory
    adapter = WebSearchAdapter("https://search.example.org")
    clock = iter([10.0, 15.5])
    monkeypatch.setattr(directory.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(adapter, "_fetch_search_results", lambda *a, **kw: ([], None))
    assert adapter._queued_search("query", user_agent="test", budget=17, read_cap=8) == ([], None, 5.5, 8)
