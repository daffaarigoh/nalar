import csv
import json
from collections import Counter

import pytest

from scripts.benchmark_facility_fallback import ROOT, SharedResponses, run_paired_benchmark, write_comparison_csv
from scripts.benchmark_facility_fallback import _evaluate_case


@pytest.mark.parametrize("expected,status,evaluation", [
    ("match", "matched_live", "matched"),
    ("match", "matched_name_only", "partial"),
    ("conflict", "matched_live", "wrong_full_match"),
    ("conflict", "reference_conflict", "conflict_detected"),
    ("reject", "matched_live", "wrong_full_match"),
    ("reject", "matched_name_only", "wrong_partial_reference"),
    ("reject", "lookup_error", "service_or_scope_unavailable"),
    ("reject", "quota_exceeded", "service_or_scope_unavailable"),
])
def test_evaluation_separates_missing_data_service_errors_and_false_matches(expected, status, evaluation):
    assert _evaluate_case(expected, status) == evaluation


def test_challenge_sample_covers_variants_wrong_locations_and_synthetic_names():
    sample = json.loads((ROOT / "data/benchmarks/jabodetabek-challenge-24-v1.json").read_text())
    assert len(sample["cases"]) == 24
    assert Counter(r["expected"] for r in sample["cases"]) == {"match": 8, "conflict": 8, "reject": 8}


def test_frozen_jabodetabek_sample_is_balanced_and_has_public_references():
    sample = json.loads((ROOT / "data/benchmarks/jabodetabek-40-v1.json").read_text())
    cases = sample["cases"]
    assert len(cases) == len({c["id"] for c in cases}) == 40
    assert Counter(c["type"] for c in cases) == {"rumah_sakit": 20, "puskesmas": 10, "klinik": 10}
    assert set(Counter(c["stratum"] for c in cases).values()) == {4}
    assert Counter(c["ownership"] for c in cases if c["type"] == "rumah_sakit") == {"pemerintah": 10, "swasta": 10}
    assert len({c["city"] for c in cases}) == 13
    assert all(c["reference_url"].startswith("https://") and c["expected"] == "match" for c in cases)


def test_shared_capture_is_immutable_and_sends_one_request():
    class Adapter:
        def __init__(self):
            self.calls = 0

        def is_configured(self):
            return True

        def lookup(self, name, city):
            self.calls += 1
            return [{"official_name": name, "city": city}], None

    a = Adapter()
    shared = SharedResponses(a)
    first, _ = shared.lookup("RS Publik", "Jakarta Pusat")
    first[0]["city"] = "Bogor"
    second, _ = shared.lookup("RS Publik", "Jakarta Pusat")
    assert a.calls == 1 and second[0]["city"] == "Jakarta Pusat"


def test_paired_benchmark_preserves_service_failure_and_reports_rescue(monkeypatch, tmp_path):
    from medika.config import Settings
    from medika.directory import EntityDirectory as RealDirectory

    class Stub:
        def __init__(self, source, rows=None, note=None):
            self.source, self.rows, self.note = source, rows or [], note

        def is_configured(self):
            return True

        def lookup(self, name, city):
            return self.rows, self.note

        def close(self):
            pass

    def factory(settings, **kwargs):
        kwargs.setdefault("web_search_adapter", Stub("web_search"))
        kwargs.setdefault("google_adapter", Stub("google_places", rows=[{
            "official_name": "RS Contoh Publik", "city": "Jakarta Pusat", "source": "google_places_live"}]))
        return RealDirectory(settings, **kwargs)

    monkeypatch.setattr("scripts.benchmark_facility_fallback.EntityDirectory", factory)
    dataset = tmp_path / "cases.json"
    dataset.write_text(json.dumps({"version": "fixture", "cases": [{
        "id": "positive", "facility_name": "RS Contoh Publik", "city": "Jakarta Pusat",
        "type": "rumah_sakit", "stratum": "Jakarta Pusat", "reference_url": "https://example.test",
        "expected": "match"}]}))
    report = run_paired_benchmark(dataset, delay=0, settings=Settings(runtime=tmp_path))
    assert report["summaries"]["primary"]["matched_live"] == 0
    assert report["summaries"]["hybrid"]["matched_live"] == 1
    assert report["rescued_ids"] == ["positive"]
    assert report["results"][0]["hybrid"]["attempts"][1]["status"] == "completed"
    assert report["shared_actual_requests"] == {"google_places": 1, "web_search": 1}
    output = tmp_path / "comparison.csv"
    write_comparison_csv(report, output)
    rows = list(csv.DictReader(output.open(encoding="utf-8-sig")))
    assert rows[0]["primary_status"] == "unverified"
    assert rows[0]["hybrid_status"] == "matched_live"
