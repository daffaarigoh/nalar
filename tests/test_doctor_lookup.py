"""Tests for doctor-facility web search verification, scoring, and privacy boundaries."""
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from medika.analysis import decide
from medika.app import create_app
from medika.config import Settings
from medika.directory import (
    EntityDirectory,
    WebSearchAdapter,
    extract_doctor_core_tokens,
    is_sufficient_doctor_name,
)
from medika.doctors import doctor_assessment
from test_baseline import TEXT, png, result
from test_web_search import HEADERS, FakeDetector, FakeProvider, FakeReader


@pytest.fixture(autouse=True)
def no_external_redirects(monkeypatch):
    monkeypatch.setattr("medika.directory.resolve_google_url", lambda *args, **kwargs: None)


def _checks(decision):
    return {item["code"]: item for item in decision["checks"]}


def test_doctor_name_normalization_and_sufficiency():
    assert extract_doctor_core_tokens("Prof. Dr. dr. Ari Fahrial Syam, Sp.PD-KGEH, MMB") == ["ari", "fahrial", "syam"]
    assert extract_doctor_core_tokens("Dr. dr. Vito Anggarino Damay, SpJP(K), M.Kes, AIFO-K") == [
        "vito",
        "anggarino",
        "damay",
    ]
    assert extract_doctor_core_tokens("drg. Andi Setiawan Budihardja, Sp.BM (K)") == [
        "andi",
        "setiawan",
        "budihardja",
    ]
    assert is_sufficient_doctor_name("dr. Ari Fahrial Syam") is True
    assert is_sufficient_doctor_name("dr. Andi") is False
    assert is_sufficient_doctor_name("dr. A. Rahman") is False
    assert is_sufficient_doctor_name(None) is False


@pytest.mark.parametrize("scenario,doctor,facility,city,results,expected_status", [
    (
        "doctor_in_title_facility_in_snippet_rscm",
        "Prof. Dr. dr. Ari Fahrial Syam, Sp.PD-KGEH",
        "RSCM",
        "Jakarta",
        [
            {
                "title": "Ari Fahrial Syam, Prof. Dr., dr., SpPD-KGEH, MMB - Dokter",
                "url": "https://www.google.com/goto?url=opaque-token",
                "snippet": "Kontak. info@rscm.co.id · Telepon : 1500 135 · Jln. Diponegoro No. 71, Jakarta.",
            }
        ],
        "affiliation_indication",
    ),
    (
        "doctor_with_middle_initial_and_siloam",
        "dr. Vito Anggarino Damay, Sp.JP(K)",
        "Siloam Hospitals",
        "Tangerang",
        [
            {
                "title": "Dr. dr. Vito A. Damay, SpJP(K)",
                "url": "https://www.google.com/goto?url=opaque-token",
                "snippet": "Dokter Spesialis Jantung di Siloam Hospitals Lippo Village.",
            }
        ],
        "affiliation_indication",
    ),
    (
        "reversed_facility_in_title_doctor_in_snippet",
        "dr. Boyke Dian Nugraha, Sp.OG",
        "Klinik Pasutri",
        "Jakarta",
        [
            {
                "title": "Klinik Utama Pasutri",
                "url": "https://www.google.com/goto?url=opaque-token",
                "snippet": "Pendiri Klinik Utama Pasutri adalah dr. Boyke Dian Nugraha, Sp.OG., MARS.",
            }
        ],
        "affiliation_indication",
    ),
    (
        "facility_mismatch_and_minggu_schedule_trap",
        "dr. Ari Fahrial Syam, Sp.PD-KGEH",
        "RSUD Pasar Minggu",
        "Jakarta",
        [
            {
                "title": "Ari Fahrial Syam, Prof. Dr., dr., SpPD-KGEH, MMB - Dokter",
                "url": "https://www.google.com/goto?url=opaque-token",
                "snippet": "Jadwal praktik Minggu. -. Lokasi. RSUP Nasional Dr. Cipto Mangunkusumo.",
            }
        ],
        "doctor_found_unlinked",
    ),
    (
        "fictional_doctor_with_single_overlapping_word",
        "dr. Hendrawan Puspito Nirmala",
        "RSUD Pasar Minggu",
        "Jakarta",
        [
            {
                "title": "Halo Sobat Sehat",
                "url": "https://www.google.com/goto?url=opaque-token",
                "snippet": "Photo by RSUD Pasar Minggu. RS Panti Nirmala terus berkomitmen melayani.",
            },
            {
                "title": "Sahabat Nirmala. Yuk mengenal lebih dalam dengan dr. Lain",
                "url": "https://www.google.com/goto?url=opaque-token",
                "snippet": "Jadwal Praktik Senin, Selasa, dan Kamis : 17.00 - 19.00 WIB.",
            },
        ],
        "not_found",
    ),
])
def test_lookup_doctor_matches_real_search_patterns(
    monkeypatch, scenario, doctor, facility, city, results, expected_status
):
    captured_queries = []

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, params=None, headers=None):
            captured_queries.append((url, params))
            return httpx.Response(200, json={"query": params["q"], "results": results})

    monkeypatch.setattr("medika.directory.httpx.Client", FakeClient)
    adapter = WebSearchAdapter("http://search.example.test:8091", count=5, lang="id")
    verdict, note = adapter.lookup_doctor(doctor, facility, city)
    assert note is None, scenario
    assert verdict["status"] == expected_status, scenario
    assert 2 <= len(captured_queries) <= 3
    assert "Pasien" not in captured_queries[0][1]["q"]


def test_hospital_experience_alone_does_not_confirm_profession(monkeypatch, tmp_path):
    queries = []

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, params=None, headers=None):
            q = params["q"]
            queries.append(q)
            if "guci medika" in q.casefold():
                return httpx.Response(200, json={"query": q, "results": [
                    {"title": "Daftar Klinik Pratama", "snippet": "Daftar fasilitas kesehatan tingkat pertama."},
                ]})
            return httpx.Response(200, json={"query": q, "results": [
                {
                    "title": "Adityana Sulistyo",
                    "snippet": "Pengalaman: Rsud cikalong wetan · Pendidikan: Universitas Islam Bandung · Lokasi: 17414.",
                }
            ]})

    monkeypatch.setattr("medika.directory.httpx.Client", FakeClient)
    settings = Settings(runtime=tmp_path, live_directory=True, web_search_base_url="http://search.example.test:8091")
    directory = EntityDirectory(settings)
    verdict = directory.verify({
        "document_type": "sick_letter",
        "doctor_name": "dr. Adityana Sulistyo",
        "facility_name": "KLINIK PRATAMA GUCI MEDIKA",
        "facility_city": "Bekasi",
    }, provider="web_search")

    assert any("pratama" not in q.casefold() and "guci medika" in q.casefold() for q in queries)
    assert any(q == "dr adityana sulistyo Bekasi" for q in queries)
    assert verdict["doctor_lookup_status"] == "name_only"
    assert doctor_assessment(verdict, "dr. Adityana Sulistyo", "Klinik Pratama Guci Medika")["confidence"] == 25
    assert [attempt["phase"] for attempt in verdict["doctor_lookup_attempts"]] == [
        "doctor_facility", "facility_roster", "doctor_city", "medical_education", "public_name",
    ]
    assert verdict["doctor_lookup_attempts"][1]["role"] == "fallback"


def test_non_medical_phd_title_is_rejected_by_medical_context_filter(monkeypatch):
    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, params=None, headers=None):
            return httpx.Response(200, json={"query": params["q"], "results": [
                {
                    "title": "Profil Dosen – Universitas Bhayangkara Jakarta Raya",
                    "snippet": "Dr. Rahmat Saputra, SH., MH, Lektor Kepala. Prodi S1 Psikologi. Fakultas Hukum.",
                }
            ]})

    monkeypatch.setattr("medika.directory.httpx.Client", FakeClient)
    adapter = WebSearchAdapter("http://search.example.test:8091", count=5, lang="id")
    verdict, note = adapter.lookup_doctor("dr. Rahmat Saputra", "Klinik Dharma Bakti Bungur", "Jakarta Pusat")
    assert note is None
    assert verdict["status"] == "not_found"


def test_short_doctor_name_skips_http_call_and_returns_insufficient_name(monkeypatch):
    def fail_if_called(*args, **kwargs):
        raise AssertionError("HTTP client must not be called for short doctor names")

    monkeypatch.setattr("medika.directory.httpx.Client", fail_if_called)
    adapter = WebSearchAdapter("http://search.example.test:8091", count=5, lang="id")
    verdict, note = adapter.lookup_doctor("dr. Andi", "RS Siloam", "Jakarta")
    assert note is None
    assert verdict["status"] == "insufficient_name"
    assert verdict["candidate_count"] == 0


@pytest.mark.parametrize("response_or_exc,expected_status,expected_note", [
    (httpx.Response(429, text="rate limit"), "quota_exceeded", "quota_exceeded"),
    (httpx.Response(503, text="unavailable"), "lookup_error", "upstream_error"),
    (httpx.Response(200, text="not-json"), "lookup_error", "schema_error"),
    (httpx.Response(200, json={"unexpected": []}), "lookup_error", "schema_error"),
    (httpx.Response(200, json={"results": [None, {}, {"title": []}]}), "lookup_error", "schema_error"),
    (httpx.ConnectError("down"), "lookup_error", "upstream_error"),
])
def test_lookup_doctor_separates_network_quota_and_schema_errors(monkeypatch, response_or_exc, expected_status, expected_note):
    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, params=None, headers=None):
            if isinstance(response_or_exc, Exception):
                raise response_or_exc
            return response_or_exc

    monkeypatch.setattr("medika.directory.httpx.Client", FakeClient)
    adapter = WebSearchAdapter("http://search.example.test:8091")
    verdict, note = adapter.lookup_doctor("dr. Ari Fahrial Syam", "RSCM", "Jakarta")
    assert note == expected_note
    assert verdict["status"] == expected_status

    assessed = doctor_assessment(
        {
            "doctor_lookup_status": verdict["status"],
            "doctor_lookup_enabled": True,
            "doctor_lookup_provider": "web_search_live",
            "doctor_matched_record": verdict["matched_record"],
            "doctor_lookup_attempts": [{"provider": "web_search_live", "status": note, "candidate_count": 0}],
        },
        "dr. Ari Fahrial Syam",
        "RSCM",
    )
    assert assessed["points"] == 0
    assert assessed["status"] == "partial"
    assert "tidak ditemukan" not in assessed["detail"].casefold()
    assert "belum ditemukan" not in assessed["detail"].casefold()


def test_doctor_assessment_states_and_malformed_record():
    not_found = doctor_assessment(
        {
            "doctor_lookup_status": "not_found",
            "doctor_lookup_enabled": True,
            "doctor_lookup_provider": "web_search_live",
            "doctor_matched_record": None,
            "doctor_lookup_attempts": [{"provider": "web_search_live", "status": "completed", "candidate_count": 5}],
        },
        "dr. Contoh Medika",
        "Klinik Contoh Medika",
    )
    assert not_found == {
        **not_found,
        "points": 0,
        "status": "partial",
        "assessment": "Belum ditemukan di web",
    }

    malformed = doctor_assessment(
        {
            "doctor_lookup_status": "matched_at_facility",
            "doctor_lookup_enabled": True,
            "doctor_matched_record": [],
        },
        "dr. Contoh Medika",
        "Klinik Contoh Medika",
    )
    assert malformed["lookup_status"] == "lookup_error"
    assert malformed["assessment"] == "Layanan terganggu"
    assert malformed["points"] == 0

    clinic_unlinked = doctor_assessment(
        {
            "doctor_lookup_status": "doctor_found_unlinked",
            "doctor_lookup_enabled": True,
            "doctor_lookup_provider": "web_search_live",
            "doctor_matched_record": {
                "matched_title": "Adityana Sulistyo",
                "matched_snippet": "Rsud cikalong wetan",
            },
        },
        "dr. Adityana Sulistyo",
        "KLINIK PRATAMA GUCI MEDIKA",
    )
    assert clinic_unlinked["points"] == 3
    assert clinic_unlinked["status"] == "partial"
    assert "mungkin belum tersedia" in clinic_unlinked["detail"].casefold()


def test_entity_directory_runs_doctor_lookup_alongside_google_places_and_skips_non_sick(tmp_path):
    class GoodGoogle:
        def is_configured(self):
            return True

        def lookup(self, facility_name, city=None):
            return [{
                "official_name": "Klinik Contoh Medika",
                "facility_type": "Klinik",
                "city": "Tangerang Selatan",
                "province": "Banten",
                "address": "Jl. Sehat No. 10, Tangerang Selatan",
                "facility_code": "gp-1",
                "source": "google_places_live",
                "source_authority": "live_places_directory",
            }], None

    class SpyWeb:
        def __init__(self):
            self.facility_calls = 0
            self.doctor_calls = []

        def is_configured(self):
            return True

        def lookup(self, facility_name, city=None):
            self.facility_calls += 1
            return [], None

        def lookup_doctor(self, doctor_name, facility_name, city=None):
            self.doctor_calls.append((doctor_name, facility_name, city))
            return {
                "status": "matched_at_facility",
                "matched_record": {
                    "doctor_name": doctor_name,
                    "facility_name": facility_name,
                    "matched_title": f"{doctor_name} - {facility_name}",
                    "matched_snippet": f"{doctor_name} praktik di {facility_name}",
                    "facility_matched": True,
                    "source": "web_search_live",
                },
                "candidate_count": 3,
            }, None

    web_spy = SpyWeb()
    directory = EntityDirectory(
        Settings(runtime=tmp_path, live_directory=True, default_search_provider="google_places"),
        google_adapter=GoodGoogle(),
        web_search_adapter=web_spy,
    )
    assert directory.status()["doctor_lookup_enabled"] is True

    full_doctor_letter = result(
        doctor_name="dr. Budi Santoso",
        transcribed_text=TEXT.replace("dr. Contoh", "dr. Budi Santoso"),
    )
    sick_verdict = directory.verify(full_doctor_letter)
    assert sick_verdict["facility_status"] == "matched_live"
    assert sick_verdict["lookup_provider"] == "google_places_live"
    assert sick_verdict["doctor_lookup_status"] == "matched_at_facility"
    assert sick_verdict["doctor_lookup_provider"] == "web_search_live"
    assert web_spy.facility_calls == 0
    assert len(web_spy.doctor_calls) == 1
    assert "Pasien" not in repr(web_spy.doctor_calls)

    short_verdict = directory.verify(result())
    assert short_verdict["doctor_lookup_status"] == "insufficient_name"
    assert len(web_spy.doctor_calls) == 1

    receipt_verdict = directory.verify(result(
        document_type="receipt",
        doctor_name="dr. Budi Santoso",
        transcribed_text=TEXT.replace("dr. Contoh", "dr. Budi Santoso"),
    ))
    assert receipt_verdict["doctor_lookup_status"] == "unverified"
    assert len(web_spy.doctor_calls) == 1


def test_small_clinic_without_stamp_or_web_presence_still_passes():
    raw = result(
        has_signature=True,
        has_qr_code=False,
        has_stamp=False,
    )
    decision = decide(raw, {
        "directory_lookup": {
            "facility_status": "not_found",
            "lookup_enabled": True,
            "lookup_provider": "web_search_live",
            "lookup_attempts": [{"provider": "web_search_live", "status": "completed", "candidate_count": 2}],
            "doctor_lookup_status": "not_found",
            "doctor_lookup_enabled": True,
            "doctor_lookup_provider": "web_search_live",
            "doctor_lookup_attempts": [{"provider": "web_search_live", "status": "completed", "candidate_count": 2}],
        }
    })
    assert decision["passed"] is True
    assert decision["score"] == 83
    params = _checks(decision)
    assert params["doctor_lookup"]["points"] == 0
    assert params["doctor_lookup"]["status"] == "partial"
    assert params["doctor_lookup"]["assessment"] == "Belum ditemukan di web"
    assert params["doctor_lookup"]["hard_fail"] is False


def test_end_to_end_upload_api_with_doctor_lookup_and_total_100_max_points(tmp_path):
    class StubGoogle:
        def is_configured(self):
            return True

        def lookup(self, name, city=None):
            return [{
                "official_name": "Klinik Contoh Medika",
                "city": "Tangerang Selatan",
                "province": "Banten",
                "address": "Jl. Sehat No. 10, Tangerang Selatan",
                "source": "google_places_live",
            }], None

    class FullDoctorProvider(FakeProvider):
        def analyze(self, images):
            return result(
                doctor_name="dr. Budi Santoso",
                transcribed_text=TEXT.replace("dr. Contoh", "dr. Budi Santoso"),
            ), {"model_ms": 5, "input_tokens": 10, "output_tokens": 10, "pages_sent": 1}

    class StubWeb:
        def is_configured(self):
            return True

        def lookup(self, name, city=None):
            return [], None

        def lookup_doctor(self, doctor_name, facility_name, city=None):
            return {
                "status": "doctor_found_unlinked",
                "matched_record": {
                    "doctor_name": doctor_name,
                    "facility_name": facility_name,
                    "matched_title": "dr. Budi Santoso - Dokter Umum",
                    "matched_snippet": "dr. Budi Santoso praktik di RS Lain.",
                    "facility_matched": False,
                    "source": "web_search_live",
                },
                "candidate_count": 4,
            }, None

    settings = Settings(
        runtime=tmp_path,
        independent_ocr_enabled=False,
        ai_detection_enabled=False,
        live_directory=True,
    )
    directory = EntityDirectory(settings, google_adapter=StubGoogle(), web_search_adapter=StubWeb())
    app = create_app(settings, provider=FullDoctorProvider(), detector=FakeDetector(), reader=FakeReader(), directory=directory)
    with TestClient(app) as client:
        response = client.post("/api/runs", data={"model": "qwen-38"}, files={"file": ("test.png", png(), "image/png")}, headers=HEADERS)
        assert response.status_code == 202
        run_id = response.json()["id"]
        for _ in range(100):
            run = client.get("/api/runs/" + run_id).json()
            if run["state"] not in {"queued", "running"}:
                break
            time.sleep(0.01)
        assert run["state"] == "completed"
        res = run["result"]
        assert sum(c["max_points"] for c in res["checks"] if c["kind"] == "weighted") == 100
        assert res["score"] == 99
        assert res["passed"] is True
        doc_check = _checks(res)["doctor_lookup"]
        assert doc_check["points"] == 3
        assert doc_check["confidence"] == 75
        assert doc_check["status"] == "partial"
        assert doc_check["assessment"] == "Profil dokter ditemukan"
        doc_exp = next(item for item in res["explanation"] if item["code"] == "doctor_lookup")
        assert doc_exp["lookup"]["doctor_lookup_status"] == "doctor_found_unlinked"
        assert doc_exp["lookup"]["doctor_matched_record"]["matched_title"] == "dr. Budi Santoso - Dokter Umum"


def test_default_web_search_timeout_and_compact_city_query(monkeypatch, tmp_path):
    assert Settings().web_search_timeout == 20.0

    queries = []

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, params=None, headers=None):
            q = params["q"]
            queries.append(q)
            if "guci medika" in q.casefold():
                return httpx.Response(200, json={"query": q, "results": []})
            return httpx.Response(200, json={"query": q, "results": [
                {
                    "title": "Adityana Sulistyo",
                    "snippet": "Dokter Umum · Rsud cikalong wetan · Bekasi.",
                }
            ]})

    monkeypatch.setattr("medika.directory.httpx.Client", FakeClient)
    adapter = WebSearchAdapter("http://search.example.test:8091")
    assert adapter.timeout == 20.0
    verdict, note = adapter.lookup_doctor("dr. Adityana Sulistyo", "Klinik Pratama Guci Medika", "Kota Bekasi")
    assert note is None
    assert verdict["status"] == "doctor_found_unlinked"
    assert queries == [
        "dr adityana sulistyo Klinik Guci Medika",
        "jadwal dokter Klinik Guci Medika Bekasi",
        "dr adityana sulistyo Bekasi",
    ]


def test_doctor_assessment_updated_labels():
    matched = doctor_assessment(
        {
            "doctor_lookup_status": "matched_at_facility",
            "doctor_lookup_enabled": True,
            "doctor_lookup_provider": "web_search_live",
            "doctor_matched_record": {
                "matched_title": "dr. Contoh Medika - Klinik Contoh Medika",
            },
        },
        "dr. Contoh Medika",
        "Klinik Contoh Medika",
    )
    assert matched["points"] == 3
    assert matched["status"] == "partial"
    assert matched["assessment"] == "Indikasi keterkaitan di web"

    unlinked = doctor_assessment(
        {
            "doctor_lookup_status": "doctor_found_unlinked",
            "doctor_lookup_enabled": True,
            "doctor_lookup_provider": "web_search_live",
            "doctor_matched_record": {
                "matched_title": "dr. Contoh Medika",
            },
        },
        "dr. Contoh Medika",
        "RS Contoh",
    )
    assert unlinked["points"] == 3
    assert unlinked["status"] == "partial"
    assert unlinked["assessment"] == "Profil dokter ditemukan"
