"""Replay the public-evidence scale with synthetic responses and no live requests."""
import json
from pathlib import Path

import pytest

from medika.config import Settings
from medika.directory import EntityDirectory, WebSearchAdapter
from medika.doctors import doctor_assessment

SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "dokter-rehat-v1"
DATA = json.loads((SAMPLES / "simulasi.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", DATA["cases"], ids=lambda case: case["id"])
def test_replay_doctor_scale(case, monkeypatch, tmp_path):
    host = "klinik.example.org"
    public_url = "https://kampus.ac.id/profil" if case.get("education") else "https://example.org/profil"
    doctor = case.get("doctor", DATA["doctor"])
    facility = DATA["facility"]
    calls = []

    def search(query, **kwargs):
        calls.append(query)
        if not case.get("title"):
            return [], case.get("error")
        url = f"https://{host}/dokter" if "official_text" in case else public_url
        return [{"title": case["title"], "snippet": case.get("snippet", ""), "url": url}], None

    def read(url, **kwargs):
        return {"status": "read", "url": url, "title": case["title"], "text": case["official_text"]}

    adapter = WebSearchAdapter("https://search.example.org", official_sources={host: (facility,)},
                               official_rosters={}, page_reader=read, url_resolver=lambda *a, **k: None)
    monkeypatch.setattr(adapter, "_fetch_search_results", search)
    monkeypatch.setattr(adapter, "lookup", lambda *a, **kw: ([], None))
    directory = EntityDirectory(Settings(runtime=tmp_path, live_directory=True, directory_fallback="none"),
                                web_search_adapter=adapter)
    try:
        lookup = directory.verify({"document_type": "sick_letter", "doctor_name": doctor,
                                   "facility_name": facility, "facility_city": DATA["city"]}, provider="web_search")
    finally:
        directory.close()
    check = doctor_assessment(lookup, doctor, facility)
    assert check["confidence"] == case["expected"]
    if "expected_status" in case:
        assert check["lookup_status"] == case["expected_status"]
    if "doctor" in case:
        assert not calls
