"""Synthetic regressions for conflicting place references and dense QR photos."""
import httpx
import numpy as np
import pytest
import zxingcpp
from PIL import Image

from medika.analysis import decide
from medika.config import Settings
from medika.directory import EntityDirectory, GooglePlacesAdapter, location_matches
from medika.documents import _decode_qr_codes
from medika.locations import issuance_relationship
from test_baseline import result


class Places:
    def __init__(self, records, note=None):
        self.records, self.note, self.calls = records, note, []

    def lookup(self, name, city=None):
        self.calls.append((name, city))
        return self.records, self.note


def candidate(city, source="google_places_live", name="Klinik Contoh Medika"):
    return {"official_name": name, "city": city, "province": "Banten",
            "source": source, "source_authority": "live_places_directory"}


@pytest.mark.parametrize("left,right,expected", [
    ("Tangerang Selatan", "South Tangerang", True),
    ("Tangsel", "South Tangerang City", True),
    ("Jakarta Selatan", "South Jakarta", True),
    ("Tangerang Selatan", "Kota Tangerang", False),
    ("Tangerang", "Tangerang Selatan", False),
    ("Kota Tangerang", "Tangerang Regency", False),
    ("Jakarta Selatan", "Jakarta Barat", False),
])
def test_bilingual_regions_remain_administratively_distinct(left, right, expected):
    assert location_matches(left, right) is expected


def test_bilingual_city_matches_google_places_for_full_points(tmp_path):
    primary = Places([candidate("South Tangerang")])
    directory = EntityDirectory(Settings(runtime=tmp_path, live_directory=True, default_search_provider="google_places"), google_adapter=primary)
    raw = result()
    lookup = directory.verify(raw)
    assert lookup["facility_status"] == "matched_live"
    assert lookup["lookup_provider"] == "google_places_live"
    assert lookup["matched_record"]["city"] == "South Tangerang"
    assert len(lookup["lookup_attempts"]) == 1
    assert primary.calls == [(raw["facility_name"], "Tangerang Selatan")]
    decision = decide(raw, {"directory_lookup": lookup})
    check = next(c for c in decision["checks"] if c["code"] == "facility_lookup")
    assert decision["passed"] is True and check["points"] == 4
    assert "Google Places" in check["detail"]


def test_wrong_city_is_reported_as_nonblocking_reference_conflict(tmp_path):
    primary = Places([candidate("Kota Tangerang")])
    lookup = EntityDirectory(Settings(runtime=tmp_path, live_directory=True, default_search_provider="google_places"),
                             google_adapter=primary).verify(result())
    assert lookup["facility_status"] == "reference_conflict"
    assert decide(result(), {"directory_lookup": lookup})["passed"] is True


def test_english_location_can_be_used_in_issue_context():
    assert issuance_relationship("Tangerang Selatan", "South Tangerang")["relation"] == "same"


@pytest.mark.parametrize("failure,expected_status", [("network", "upstream_error"), ("schema", "schema_error")])
def test_google_places_failures_are_distinct_from_empty_results(monkeypatch, tmp_path, failure, expected_status):
    calls = []

    class Client:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, *args, **kwargs):
            calls.append(kwargs)
            if failure == "network":
                raise httpx.ConnectError("unavailable")
            return httpx.Response(200, json={"unexpected": "schema"})

    monkeypatch.setattr("medika.directory.httpx.Client", Client)
    adapter = GooglePlacesAdapter("google-test-key")
    assert adapter.lookup("Klinik Contoh Medika", "Tangerang Selatan") == ([], expected_status)
    assert len(calls) == 1

    directory = EntityDirectory(Settings(runtime=tmp_path, live_directory=True), google_adapter=adapter)
    lookup = directory.verify(result())
    assert lookup["facility_status"] == "lookup_error"
    assert decide(result(), {"directory_lookup": lookup})["passed"] is True

    class EmptyClient(Client):
        def post(self, *args, **kwargs):
            calls.append(kwargs)
            return httpx.Response(200, json={})

    monkeypatch.setattr("medika.directory.httpx.Client", EmptyClient)
    assert adapter.lookup("Klinik Contoh Medika", "Tangerang Selatan") == ([], None)


@pytest.mark.parametrize("position", [(200, 200), (3300, 200), (200, 2200), (3300, 2200)])
def test_dense_qr_is_read_from_original_pixels_anywhere_on_the_page(position):
    payload = "https://verify.example.test/letter/" + "abcdefgh12345678" * 24
    barcode = zxingcpp.create_barcode(payload, zxingcpp.BarcodeFormat.QRCode, ec_level="H")
    qr = Image.fromarray(np.asarray(barcode.to_image(scale=3))).convert("RGB")
    page = Image.new("RGB", (4200, 3100), "white")
    page.paste(qr, position)
    # This tests before the vision-model thumbnail reduces a dense code's module size.
    output = _decode_qr_codes(page)
    assert output == [{"text": payload, "domain": "verify.example.test"}]


def test_qr_decode_does_not_contact_payload_url(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("QR URLs must never be fetched")

    monkeypatch.setattr(httpx, "get", forbidden)
    monkeypatch.setattr(httpx.Client, "get", forbidden)
    payload = "https://untrusted.example.test/verification"
    barcode = zxingcpp.create_barcode(payload, zxingcpp.BarcodeFormat.QRCode)
    image = Image.fromarray(np.asarray(barcode.to_image(scale=5))).convert("RGB")
    assert _decode_qr_codes(image)[0]["text"] == payload


def test_decoder_engine_failure_is_a_processing_error(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("QR engine unavailable")

    monkeypatch.setattr(zxingcpp, "read_barcodes", broken)
    with pytest.raises(RuntimeError, match="QR engine unavailable"):
        _decode_qr_codes(Image.new("RGB", (300, 400), "white"))


def test_visible_but_undecodable_qr_explanation_does_not_claim_absence_or_forgery():
    decision = decide(result(has_signature=False, has_qr_code=True, has_stamp=True),
                      {"qr_readable": {"detected": False}})
    check = next(c for c in decision["checks"] if c["code"] == "authorization")
    assert decision["passed"] is False and check["hard_fail"]
    assert "model melihat QR" in check["detail"]
    assert "belum berhasil didekode" in check["detail"]
    assert "bukan bukti surat palsu" in check["detail"]


def test_query_sanitization_and_address_aware_branch_matching(monkeypatch, tmp_path):
    from medika.directory import _sanitize_search_query

    assert _sanitize_search_query("Brawijaya Hospital - Bojongsari", "Depok") == "Brawijaya Hospital Bojongsari Depok"
    assert _sanitize_search_query("Apotek K-24 Tebet", "Jakarta Selatan") == "Apotek K-24 Tebet Jakarta Selatan"

    queries = []

    class BranchClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, *args, **kwargs):
            queries.append(kwargs["json"]["textQuery"])
            return httpx.Response(
                200,
                json={
                    "places": [
                        {
                            "id": "place-brawijaya-depok",
                            "displayName": {"text": "Brawijaya Hospital - Depok"},
                            "formattedAddress": "Jl. Raya Ciputat - Parung, Bojongsari Baru, Kec. Bojongsari, Kota Depok, Jawa Barat 16516",
                            "primaryType": "hospital",
                            "types": ["hospital", "health"],
                            "addressComponents": [
                                {"longText": "Indonesia", "shortText": "ID", "types": ["country"]},
                                {"longText": "Jawa Barat", "shortText": "Jawa Barat", "types": ["administrative_area_level_1"]},
                                {"longText": "Kota Depok", "shortText": "Kota Depok", "types": ["administrative_area_level_2"]},
                                {"longText": "Kecamatan Bojongsari", "shortText": "Bojongsari", "types": ["administrative_area_level_3"]},
                            ],
                        }
                    ]
                },
            )

    monkeypatch.setattr("medika.directory.httpx.Client", BranchClient)
    adapter = GooglePlacesAdapter("google-test-key")
    directory = EntityDirectory(Settings(runtime=tmp_path, live_directory=True), google_adapter=adapter)

    # Matching branch: letterhead says Bojongsari, Maps name says Depok, address contains Bojongsari.
    letter = result(
        facility_name="Brawijaya Hospital - Bojongsari",
        facility_city="Depok",
        issue_city="Depok",
        facility_address="Jl. Raya Parung Ciputat, Bojongsari, Depok",
        stamp_text="Brawijaya Hospital - Bojongsari",
        transcribed_text=(
            "Brawijaya Hospital - Bojongsari\n"
            "Jl. Raya Parung Ciputat, Bojongsari, Depok\n"
            "No. 012/SKS/XI/2026\nSurat Keterangan Sakit\n"
            "Nama: Pasien Contoh\nPasien memerlukan istirahat selama 3 hari.\n"
            "Mulai: 2026-11-20\nSampai: 2026-11-22\n"
            "Depok, 2026-11-20\nDokter: dr. Contoh\nSIP: 123/SIP/2026\n"
        ),
    )
    verdict = directory.verify(letter)
    assert queries == ["Brawijaya Hospital Bojongsari Depok"]
    assert verdict["facility_status"] == "matched_live"
    assert verdict["matched_record"]["official_name"] == "Brawijaya Hospital - Depok"
    check = next(c for c in decide(letter, {"directory_lookup": verdict})["checks"] if c["code"] == "facility_lookup")
    assert check["points"] == 4

    # Different branch (Kemang) must NOT match Bojongsari Depok address.
    other_branch = directory.verify({"facility_name": "Brawijaya Hospital - Kemang", "facility_city": "Depok"})
    assert other_branch["facility_status"] == "unverified"

    # Fictional brand + Bojongsari must NOT match Brawijaya Hospital - Depok.
    fictional = directory.verify({"facility_name": "RS Fiktif Bojongsari", "facility_city": "Depok"})
    assert fictional["facility_status"] == "unverified"

    # Wrong city must still trigger reference_conflict.
    wrong_city = directory.verify({"facility_name": "Brawijaya Hospital - Bojongsari", "facility_city": "Surabaya"})
    assert wrong_city["facility_status"] == "reference_conflict"
