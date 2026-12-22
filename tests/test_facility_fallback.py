import pytest

from medika.config import Settings
from medika.directory import EntityDirectory


class Stub:
    def __init__(self, source, *, city=None, note=None, configured=True):
        self.source, self.city, self.note, self.configured = source, city, note, configured
        self.calls = []

    def is_configured(self):
        return self.configured

    def lookup(self, name, city):
        self.calls.append((name, city))
        rows = [{"official_name": name, "city": self.city, "source": self.source + "_live"}] if self.city else []
        return rows, self.note


@pytest.mark.parametrize("first_city,note,expected", [
    ("Bandung", None, ["web_search_live"]),
    (None, None, ["web_search_live", "google_places_live"]),
    ("Medan", None, ["web_search_live", "google_places_live"]),
    (None, "upstream_error", ["web_search_live", "google_places_live"]),
    (None, "schema_error", ["web_search_live", "google_places_live"]),
    (None, "quota_exceeded", ["web_search_live", "google_places_live"]),
])
def test_lisa_then_google_stops_at_name_and_city_match(tmp_path, first_city, note, expected):
    web = Stub("web_search", city=first_city, note=note)
    google = Stub("google_places", city="Bandung")
    directory = EntityDirectory(Settings(runtime=tmp_path, live_directory=True), web_search_adapter=web, google_adapter=google)
    result = directory.verify({"facility_name": "RS Contoh Publik", "facility_city": "Bandung", "patient_name": "Private patient", "diagnosis": "Private diagnosis"})
    assert result["facility_status"] == "matched_live"
    assert [a["provider"] for a in result["lookup_attempts"]] == expected
    assert directory.facility_chain() == ["web_search", "google_places"]
    assert web.calls == [("RS Contoh Publik", "Bandung")]
    assert google.calls == ([("RS Contoh Publik", "Bandung")] if len(expected) == 2 else [])
    assert set(directory.status()["providers"]) == {"web_search", "google_places"}


@pytest.mark.parametrize("explicit,disabled", [(True, False), (False, True)])
def test_explicit_or_disabled_fallback_uses_one_provider(tmp_path, explicit, disabled):
    web, google = Stub("web_search"), Stub("google_places", city="Bandung")
    directory = EntityDirectory(Settings(runtime=tmp_path, live_directory=True, directory_fallback="none" if disabled else "google_places"), web_search_adapter=web, google_adapter=google)
    directory.verify({"facility_name": "RS Contoh Publik", "facility_city": "Bandung"}, provider="web_search" if explicit else None)
    assert not google.calls


def test_two_service_failures_are_not_a_negative_facility_result(tmp_path):
    directory = EntityDirectory(Settings(runtime=tmp_path, live_directory=True),
        web_search_adapter=Stub("web_search", note="schema_error"),
        google_adapter=Stub("google_places", note="upstream_error"))
    result = directory.verify({"facility_name": "RS Contoh Publik", "facility_city": "Bandung"})
    assert result["facility_status"] == "lookup_error"


def test_unconfigured_services_are_not_a_negative_facility_result(tmp_path):
    directory = EntityDirectory(Settings(runtime=tmp_path, live_directory=True),
        web_search_adapter=Stub("web_search", note="not_configured", configured=False),
        google_adapter=Stub("google_places", configured=False))
    result = directory.verify({"facility_name": "RS Contoh Publik", "facility_city": "Bandung"})
    assert result["facility_status"] == "lookup_error"
