from collections import Counter

from scripts.benchmark_helpdesk import KINDS, TEAMS, dataset
from scripts.evaluate_helpdesk import evaluate, metrics


def test_reference_coverage():
    rows = dataset()
    assert len(rows) == len({r["description"] for r in rows}) == 110
    assert {r["team"] for r in rows} == set(TEAMS) | {""}
    assert Counter(r["request_kind"] for r in rows) == dict.fromkeys([*KINDS, ""], 10)


def test_controls_and_errors_excluded():
    result = evaluate([dict(error=502, team="APP_DEV"),
                       dict(team="", status="review", clarity="unclear", elapsed_ms=4)])
    assert result["errors"] == result["controls_review"] == 1
    assert result["labeled"] == 0 and result["team"]["accuracy"] is None


def test_matrix_and_macro_f1():
    rows = [dict(team=k, team_pred="A", team_alternatives=["B"]) for k in "AB"]
    result = metrics(rows, "team", ["A", "B"])
    assert result["matrix"]["B"]["A"] == 1
    assert result["accuracy"] == .5 and result["top3"] == 2
    assert result["macro_f1"] == 1/3
