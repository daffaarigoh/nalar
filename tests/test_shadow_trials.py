import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from medika.app import create_app
from medika.config import Settings
from medika.shadow import evidence
from scripts.report_trials import build


def test_no_live_letter_comparison(tmp_path):
    app = create_app(Settings(runtime=tmp_path, decision_url="https://example.invalid"))
    with TestClient(app) as client:
        client.headers["x-medika-request"] = "dashboard"
        assert client.post("/api/runs/synthetic/compare").status_code == 404


def test_benchmark_keeps_only_check_statuses():
    result = {"fields": {"patient_name": "PRIVATE"}, "score": 89, "passed": False,
              "checks": [{"code": "dates_valid", "status": "fail", "hard_fail": True, "detail": "PRIVATE"}]}
    assert evidence(result) == {"dates_valid": "required_failed"}


def test_shadow_rejects_untrusted_data():
    for key, value in (("code", "private"), ("status", "private")):
        item = {"code": "patient_name", "status": "pass", key: value}
        with pytest.raises(HTTPException):
            evidence({"checks": [item], "passed": True})


def test_trials_split_and_scoring():
    report = build()
    dev = {t["id"][:-1] for t in report["tickets"] if t["split"] == "dev"}
    test = {t["id"][:-1] for t in report["tickets"] if t["split"] == "test"}
    assert not dev & test and len(dev) == 20 and len(test) == 80
    for model in report["models"].values():
        stats = model["test"]
        assert stats["total"] == 160
        assert stats["joint"] <= min(stats[k]["correct"] for k in ("team", "request_kind"))
