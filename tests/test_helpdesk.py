import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from medika.app import create_app
from medika.config import Settings
from medika.helpdesk import QUESTIONS, Helpdesk, Ticket, recommendation


def answers(team="APP_DEV", kind="bug", clarity="clear", confidence=.95):
    result = {}
    for key, code in zip(QUESTIONS, (team, kind, clarity)):
        choices = QUESTIONS[key]["criteria"]
        result[key] = dict(type="choice", choice=code, confidence=confidence,
                           probabilities={k: float(k == code) for k in choices})
    return result


@pytest.mark.parametrize("kind", QUESTIONS["request_kind"]["criteria"])
def test_rules(kind):
    r = recommendation(answers(kind=kind))
    assert r["requires_head_review"] == (kind in ("new_feature", "change_request"))
    assert r["requires_approval"] == (kind in ("new_feature", "change_request", "access", "provisioning"))


def test_review():
    for team in ("PRODUCT", "SOLUTION_DELIVERY"):
        r = recommendation(answers(team=team))
        assert not r["forward_available"] and r["status"] == "review"
    assert recommendation(answers(clarity="unclear"))["status"] == "review"
    assert recommendation(answers(confidence=.69))["status"] == "review"
    assert recommendation(answers(confidence=.8))["status"] == "confirm"
    assert recommendation(answers(confidence=.94))["status"] == "confirm"
    assert recommendation(answers(confidence=.95))["status"] == "high"


def test_dashboard(tmp_path, monkeypatch):
    def respond(self, url, **kwargs):
        assert url == "https://example.invalid/v1/systemone"
        assert kwargs["json"]["questions"] == QUESTIONS
        return httpx.Response(200, json={"answers": answers()}, request=httpx.Request("POST", url))

    settings = Settings(runtime=tmp_path, decision_url="https://example.invalid")
    path = "/api/helpdesk/classify"
    body = {"title": "Aplikasi", "description": "Gagal simpan"}
    with TestClient(create_app(settings)) as client:
        assert client.get("/helpdesk").status_code == 200
        assert client.post(path, json=body).status_code == 403
        client.headers["x-medika-request"] = "dashboard"
        assert client.post(path, json=dict(body, model="other")).status_code == 422
        assert client.post(path, json=dict(body, title=" ")).status_code == 422
        monkeypatch.setattr(httpx.Client, "post", respond)
        r = client.request("POST", path, json=body)
        assert r.json()["status"] == "high"


def test_service_errors(monkeypatch):
    service = Helpdesk("https://example.invalid")
    ticket = Ticket(title="Tes", description="Tes")
    def timeout(*args, **kwargs):
        raise httpx.ReadTimeout("timeout")

    for status, post in [(504, timeout), (502, lambda *a, **k: httpx.Response(
            200, json={"answers": answers(team="invalid")}, request=httpx.Request("POST", service.url)))]:
        monkeypatch.setattr(httpx.Client, "post", post)
        with pytest.raises(HTTPException) as error:
            service.classify(ticket)
        assert error.value.status_code == status
    assert service.slots.acquire(False) and service.slots.acquire(False)
    with pytest.raises(HTTPException) as error:
        service.classify(ticket)
    assert error.value.status_code == 503


def test_workflow_choices_and_automatic_classification(tmp_path):
    import re

    with TestClient(create_app(Settings(runtime=tmp_path))) as client:
        modules = {"/": "Rehat", "/helpdesk": "Desk", "/evaluation": "Evaluation"}
        for path, module in modules.items():
            page = client.get(path).text
            assert f"<title>NALAR {module} ·" in page
            nav = page.split('<nav class="workflows"')[1].split("</nav>")[0]
            assert re.findall(r'href="([^"]+)"', nav) == list(modules)
            assert f'href="{path}" aria-current="page"' in nav
        page = client.get("/helpdesk").text
        assert "<select" not in page
        assert 'id="team"' in page and 'id="kind"' in page
        assert 'href="/evaluation"' in page
