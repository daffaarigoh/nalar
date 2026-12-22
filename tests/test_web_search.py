"""Tests for internal WebSearchAdapter, multi-provider EntityDirectory, and FastAPI selection."""
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from medika import config
from medika.app import create_app
from medika.config import Settings
from medika.directory import EntityDirectory, WebSearchAdapter
from medika.documents import PreparedDocument
from medika.facilities import facility_assessment
from test_baseline import png, result


HEADERS = {"X-Medika-Request": "dashboard"}


class FakeReader:
    def read(self, data, doc):
        return PreparedDocument(images=["data:image/png;base64,a"], method="image_direct", signals={"is_blank": False}, preprocess_ms=1)


class FakeProvider:
    model = "qwen-38"

    def is_configured(self):
        return True

    def check(self):
        return {"configured": True, "ready": True, "model": self.model}

    def public(self):
        return {"configured": True, "model": self.model, "provider": "baseline", "mode": "vision_llm", "prompt_version": "test"}

    def analyze(self, images):
        return result(), {"model_ms": 5, "input_tokens": 10, "output_tokens": 10, "pages_sent": 1}


class FakeDetector:
    def public(self):
        return {"enabled": False, "available": True, "threshold": 0.95}

    def analyze(self, prepared):
        return {"enabled": False, "status": "disabled"}


def test_web_search_settings_load_validation_and_secret_redaction(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    for name in (
        "MEDIKA_WEB_SEARCH_URL",
        "MEDIKA_WEB_SEARCH_TIMEOUT",
        "MEDIKA_WEB_SEARCH_COUNT",
        "MEDIKA_WEB_SEARCH_LANG",
        "MEDIKA_DIRECTORY_PROVIDER",
        "MEDIKA_DIRECTORY_FALLBACK",
    ):
        monkeypatch.delenv(name, raising=False)

    secret_url = "http://internal-search.example.test:8091"
    (tmp_path / ".env").write_text(
        f"MEDIKA_WEB_SEARCH_URL={secret_url}/\n"
        "MEDIKA_WEB_SEARCH_TIMEOUT=12.5\n"
        "MEDIKA_WEB_SEARCH_COUNT=8\n"
        "MEDIKA_WEB_SEARCH_LANG=id\n"
        "MEDIKA_DIRECTORY_PROVIDER=web_search\n"
        "MEDIKA_DIRECTORY_FALLBACK=none\n"
    )
    settings = Settings.load()
    assert settings.web_search_base_url == secret_url
    assert settings.web_search_timeout == 12.5
    assert settings.web_search_count == 8
    assert settings.web_search_lang == "id"
    assert settings.default_search_provider == "web_search"
    assert settings.directory_fallback == "none"
    assert settings.validate_web_search() is True
    assert secret_url not in repr(settings)

    monkeypatch.setenv("MEDIKA_DIRECTORY_FALLBACK", "invalid_value")
    assert Settings.load().directory_fallback == "google_places"

    invalid = Settings(web_search_base_url="http://user:pass@internal-search.example.test:8091")
    assert invalid.validate_web_search() is False


def test_web_search_adapter_parses_results_dki_and_detects_city_conflict(monkeypatch, tmp_path):
    calls = []

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            calls.append((url, kwargs))
            return httpx.Response(
                200,
                json={
                    "query": "RSUD Pasar Minggu Surabaya",
                    "results": [
                        {
                            "title": "Profil - RSUD Pasar Minggu",
                            "url": "https://www.google.com/goto?url=example",
                            "snippet": "Rumah Sakit Umum Daerah Pasar Minggu terletak di Jl. TB Simatupang, Pasar Minggu, DKI Jakarta.",
                            "published": None,
                        },
                        {
                            "title": "Apotek Pasar Minggu Jaya",
                            "url": "https://www.google.com/goto?url=apotek",
                            "snippet": "Apotek terdekat di Pasar Minggu, Jakarta Selatan.",
                            "published": None,
                        },
                    ],
                },
            )

    monkeypatch.setattr("medika.directory.httpx.Client", FakeClient)
    adapter = WebSearchAdapter("http://search.example.test:8091", count=5, lang="id")
    records, note = adapter.lookup("RSUD Pasar Minggu", "Surabaya")
    assert note is None
    assert len(records) == 1
    assert records[0]["official_name"] == "RSUD Pasar Minggu"
    assert records[0]["city"] == "Jakarta Selatan"
    assert records[0]["province"] == "DKI Jakarta"
    assert records[0]["source"] == "web_search_live"
    assert len(calls) == 1

    # Because query_city ("Surabaya") is never copied into matched city, EntityDirectory detects conflict.
    directory = EntityDirectory(Settings(runtime=tmp_path, live_directory=True), web_search_adapter=adapter)
    verdict = directory.verify({"facility_name": "RSUD Pasar Minggu", "facility_city": "Surabaya"}, provider="web_search")
    assert verdict["facility_status"] == "reference_conflict"
    assert verdict["requested_provider"] == "web_search"
    assert verdict["lookup_attempts"] == [{"provider": "web_search_live", "status": "completed", "candidate_count": 1}]

    # Matching city gets matched_live and Web Search Internal explanation.
    ok_verdict = directory.verify({"facility_name": "RSUD Pasar Minggu", "facility_city": "Jakarta Selatan"}, provider="web_search")
    assert ok_verdict["facility_status"] == "matched_live"
    assessed = facility_assessment(ok_verdict, "RSUD Pasar Minggu")
    assert assessed["points"] == 4
    assert "Web Search Internal" in assessed["detail"]


def test_web_search_rejects_fictional_partial_matches_and_respects_jabodetabek_scope(monkeypatch):
    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            q = kwargs.get("params", {}).get("q", "")
            if "Fiktif" in q:
                return httpx.Response(
                    200,
                    json={
                        "query": q,
                        "results": [
                            {
                                "title": "Klinik Harapan Bunda - Jakarta Selatan",
                                "url": "https://www.google.com/goto?url=example",
                                "snippet": "Klinik kesehatan umum di Jakarta Selatan.",
                                "published": None,
                            }
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "query": q,
                    "results": [
                        {
                            "title": "RSUP Dr. Hasan Sadikin Bandung",
                            "url": "https://www.google.com/goto?url=rshs",
                            "snippet": "Rumah sakit rujukan Jawa Barat di Kota Bandung.",
                            "published": None,
                        }
                    ],
                },
            )

    monkeypatch.setattr("medika.directory.httpx.Client", FakeClient)
    adapter = WebSearchAdapter("http://search.example.test:8091", scope="jabodetabek")
    assert adapter.lookup("Klinik Harapan Bunda Sejati Fiktif", "Jakarta Selatan") == ([], None)
    assert adapter.lookup("RSUP Dr. Hasan Sadikin", "Bandung") == ([], None)


@pytest.mark.parametrize(
    "status_code,body,exc,expected_note",
    [
        (429, {"detail": "rate limit"}, None, "quota_exceeded"),
        (503, {"detail": "down"}, None, "upstream_error"),
        (200, {"unexpected": "schema"}, None, "schema_error"),
        (200, None, httpx.ConnectError("down"), "upstream_error"),
        (200, {"query": "test", "results": []}, None, None),
    ],
)
def test_web_search_errors_stay_distinct_from_empty_results(monkeypatch, tmp_path, status_code, body, exc, expected_note):
    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            if exc is not None:
                raise exc
            return httpx.Response(status_code, json=body)

    monkeypatch.setattr("medika.directory.httpx.Client", FakeClient)
    adapter = WebSearchAdapter("http://search.example.test:8091")
    records, note = adapter.lookup("Klinik Contoh Medika", "Tangerang Selatan")
    assert records == []
    assert note == expected_note

    directory = EntityDirectory(Settings(runtime=tmp_path, live_directory=True), web_search_adapter=adapter)
    verdict = directory.verify({"facility_name": "Klinik Contoh Medika", "facility_city": "Tangerang Selatan"}, provider="web_search")
    expected_status = "quota_exceeded" if expected_note == "quota_exceeded" else ("unverified" if expected_note is None else "lookup_error")
    assert verdict["facility_status"] == expected_status
    assessed = facility_assessment(verdict, "Klinik Contoh Medika")
    if expected_note is None:
        assert assessed["assessment"] == "Tidak ditemukan"
        assert "Web Search Internal" in assessed["detail"]
    else:
        assert "tidak ditemukan" not in assessed["detail"].casefold()


def test_api_search_provider_selection_and_url_redaction(monkeypatch, tmp_path):
    secret_url = "http://internal-search-secret.example.test:8091"

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            if url.endswith("/healthz"):
                return httpx.Response(200, json={"status": "ok"})
            return httpx.Response(
                200,
                json={
                    "query": "Klinik Contoh Medika Tangerang Selatan",
                    "results": [
                        {
                            "title": "Klinik Contoh Medika",
                            "url": "https://www.google.com/goto?url=klinik",
                            "snippet": "Klinik layanan kesehatan di Tangerang Selatan, Banten.",
                            "published": None,
                        }
                    ],
                },
            )

    monkeypatch.setattr("medika.directory.httpx.Client", FakeClient)
    settings = Settings(
        runtime=tmp_path,
        independent_ocr_enabled=False,
        ai_detection_enabled=False,
        live_directory=True,
        web_search_base_url=secret_url,
    )
    app = create_app(settings, provider=FakeProvider(), detector=FakeDetector(), reader=FakeReader())
    with TestClient(app) as client:
        health = client.get("/api/health").json()
        assert secret_url not in json.dumps(health)
        assert health["default_search_provider"] == "web_search"
        assert [p["id"] for p in health["search_providers"]] == ["google_places", "web_search"]
        assert health["directory"]["providers"]["web_search"]["configured"] is True

        check = client.post("/api/provider/check", headers=HEADERS).json()
        assert secret_url not in json.dumps(check)
        web_info = next(p for p in check["search_providers"] if p["id"] == "web_search")
        assert web_info["configured"] is True and web_info["ready"] is True

        bad = client.post(
            "/api/runs",
            data={"model": "qwen-38", "search_provider": "http://evil.invalid"},
            files={"file": ("test.png", png(), "image/png")},
            headers=HEADERS,
        )
        assert bad.status_code == 422

        resp = client.post(
            "/api/runs",
            data={"model": "qwen-38", "search_provider": "web_search"},
            files={"file": ("test.png", png(), "image/png")},
            headers=HEADERS,
        )
        assert resp.status_code == 202
        run_id = resp.json()["id"]
        for _ in range(100):
            run = client.get("/api/runs/" + run_id).json()
            if run["state"] not in {"queued", "running"}:
                break
            time.sleep(0.01)
        assert run["state"] == "completed"
        assert run["search_provider"] == "web_search"
        assert run["search_provider_label"] == "Web Search (Internal)"
        dir_lookup = run["result"]["verification_signals"]["directory_lookup"]
        assert dir_lookup["requested_provider"] == "web_search"
        assert dir_lookup["lookup_provider"] == "web_search_live"
        assert dir_lookup["facility_status"] == "matched_live"

    # Unconfigured web_search returns 503 cleanly, while default request still succeeds (202).
    unconfigured = Settings(runtime=tmp_path / "unconf", independent_ocr_enabled=False, ai_detection_enabled=False)
    with TestClient(create_app(unconfigured, provider=FakeProvider(), detector=FakeDetector(), reader=FakeReader())) as client:
        denied = client.post(
            "/api/runs",
            data={"model": "qwen-38", "search_provider": "web_search"},
            files={"file": ("test.png", png(), "image/png")},
            headers=HEADERS,
        )
        assert denied.status_code == 503
        default_ok = client.post(
            "/api/runs",
            data={"model": "qwen-38"},
            files={"file": ("test.png", png(), "image/png")},
            headers=HEADERS,
        )
        assert default_ok.status_code == 202


@pytest.mark.parametrize("google_note", ["quota_exceeded", "upstream_error", None])
def test_automatic_fallback_from_google_places_to_web_search(tmp_path, google_note):
    class StubGoogle:
        def __init__(self):
            self.calls = []

        def is_configured(self):
            return True

        def lookup(self, name, city=None):
            self.calls.append((name, city))
            return [], google_note

    class StubWeb:
        def __init__(self):
            self.calls = []

        def is_configured(self):
            return True

        def lookup(self, name, city=None):
            self.calls.append((name, city))
            return [
                {
                    "official_name": "Klinik Contoh Medika",
                    "facility_type": "Klinik",
                    "city": "Tangerang Selatan",
                    "province": "Banten",
                    "address": "Tangerang Selatan, Banten",
                    "facility_code": "",
                    "source": "web_search_live",
                    "source_authority": "live_web_search",
                }
            ], None

    google_stub = StubGoogle()
    web_stub = StubWeb()
    settings = Settings(runtime=tmp_path, live_directory=True, default_search_provider="google_places", directory_fallback="web_search")
    directory = EntityDirectory(settings, google_adapter=google_stub, web_search_adapter=web_stub)
    verdict = directory.verify(result())
    assert len(google_stub.calls) == 1
    assert len(web_stub.calls) == 1
    assert verdict["facility_status"] == "matched_live"
    assert verdict["lookup_provider"] == "web_search_live"
    assert len(verdict["lookup_attempts"]) == 2
    assert verdict["lookup_attempts"][1]["role"] == "fallback"
    assessed = facility_assessment(verdict, "Klinik Contoh Medika")
    assert assessed["points"] == 4
    assert "Web Search Internal" in assessed["detail"]

    # Explicit provider="google_places" must not trigger cross-provider fallback.
    web_stub.calls.clear()
    explicit = directory.verify(result(), provider="google_places")
    assert len(web_stub.calls) == 0
    assert explicit["facility_status"] == ("quota_exceeded" if google_note == "quota_exceeded" else ("lookup_error" if google_note == "upstream_error" else "unverified"))

    # directory_fallback="none" disables automatic fallback.
    no_fb_dir = EntityDirectory(
        Settings(runtime=tmp_path / "nofb", live_directory=True, default_search_provider="google_places", directory_fallback="none"),
        google_adapter=google_stub,
        web_search_adapter=web_stub,
    )
    no_fb = no_fb_dir.verify(result())
    assert len(web_stub.calls) == 0
    assert no_fb["facility_status"] == explicit["facility_status"]


def test_no_fallback_when_google_places_already_matches(tmp_path):
    class GoodGoogle:
        def is_configured(self):
            return True

        def lookup(self, name, city=None):
            return [
                {
                    "official_name": "Klinik Contoh Medika",
                    "facility_type": "Klinik",
                    "city": "Tangerang Selatan",
                    "province": "Banten",
                    "address": "Jl. Sehat No. 10, Tangerang Selatan",
                    "facility_code": "gp-1",
                    "source": "google_places_live",
                    "source_authority": "live_places_directory",
                }
            ], None

    class SpyWeb:
        def __init__(self):
            self.calls = 0

        def is_configured(self):
            return True

        def lookup(self, name, city=None):
            self.calls += 1
            return [], None

    web_spy = SpyWeb()
    directory = EntityDirectory(
        Settings(runtime=tmp_path, live_directory=True, default_search_provider="google_places", directory_fallback="web_search"),
        google_adapter=GoodGoogle(),
        web_search_adapter=web_spy,
    )
    verdict = directory.verify(result())
    assert verdict["facility_status"] == "matched_live"
    assert verdict["lookup_provider"] == "google_places_live"
    assert web_spy.calls == 0


@pytest.mark.parametrize("google_note", [None, "quota_exceeded", "upstream_error", "schema_error"])
@pytest.mark.parametrize("mode", ["automatic", "explicit", "disabled", "unconfigured"])
def test_dashboard_upload_respects_server_fallback_policy(tmp_path, google_note, mode):
    class SearchStub:
        def __init__(self, records, note=None, configured=True):
            self.records, self.note, self.configured = records, note, configured
            self.calls = []

        def is_configured(self):
            return self.configured

        def lookup(self, name, city=None):
            self.calls.append((name, city))
            return self.records, self.note

    settings = Settings(
        runtime=tmp_path, independent_ocr_enabled=False, ai_detection_enabled=False,
        live_directory=True, default_search_provider="google_places", directory_fallback="none" if mode == "disabled" else "web_search",
    )
    google = SearchStub([], google_note)
    web = SearchStub([{
        "official_name": "Klinik Contoh Medika", "city": "Tangerang Selatan",
        "province": "Banten", "address": "Tangerang Selatan, Banten",
        "source": "web_search_live", "source_authority": "live_web_search",
    }], configured=mode != "unconfigured")
    directory = EntityDirectory(settings, google_adapter=google, web_search_adapter=web)
    app = create_app(settings, provider=FakeProvider(), detector=FakeDetector(), reader=FakeReader(), directory=directory)
    data = {"model": "qwen-38"}
    if mode == "explicit":
        data["search_provider"] = "google_places"
    with TestClient(app) as client:
        response = client.post("/api/runs", data=data,
                               files={"file": ("test.png", png(), "image/png")}, headers=HEADERS)
        assert response.status_code == 202
        run_id = response.json()["id"]
        for _ in range(100):
            run = client.get("/api/runs/" + run_id).json()
            if run["state"] not in {"queued", "running"}:
                break
            time.sleep(0.01)
        assert run["state"] == "completed"
        assert run["search_provider"] == "google_places"
        lookup = run["result"]["verification_signals"]["directory_lookup"]
        assert len(google.calls) == 1
        if mode == "automatic":
            assert len(web.calls) == 1
            assert lookup["facility_status"] == "matched_live"
            assert lookup["lookup_provider"] == "web_search_live"
            assert lookup["lookup_attempts"][1]["role"] == "fallback"
            check = next(c for c in run["result"]["checks"] if c["code"] == "facility_lookup")
            assert check["points"] == 4 and "Web Search" in check["detail"]
        else:
            assert web.calls == []
            assert len(lookup["lookup_attempts"]) == 1
            assert lookup["facility_status"] == (
                "quota_exceeded" if google_note == "quota_exceeded"
                else "lookup_error" if google_note in {"upstream_error", "schema_error"}
                else "unverified"
            )
