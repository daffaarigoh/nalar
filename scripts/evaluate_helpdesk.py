"""Compute classification metrics offline from a saved run."""
import csv
import hashlib
import json
from math import ceil

from scripts.benchmark_helpdesk import AXES, DATA, OUT, dataset


def correct(row):
    return all(row[k] == row[k + "_pred"] for k in AXES)


def metrics(rows, key, labels):
    matrix = {label: dict.fromkeys(labels, 0) for label in labels}
    hits = top3 = 0
    for r in rows:
        actual, pred = r[key], r[key + "_pred"]
        matrix[actual][pred] += 1
        hits += actual == pred
        top3 += actual in [pred, *r.get(key + "_alternatives", [])]
    classes = {}
    for label in labels:
        tp = matrix[label][label]
        support = sum(matrix[label].values())
        predicted = sum(row[label] for row in matrix.values())
        classes[label] = dict(support=support, correct=tp, precision=tp / max(predicted, 1),
                              recall=tp / max(support, 1), f1=2 * tp / max(support + predicted, 1))
    return dict(correct=hits, top3=top3 if rows and key + "_alternatives" in rows[0] else None, accuracy=hits / len(rows) if rows else None,
                macro_f1=sum(c["f1"] for c in classes.values()) / len(labels),
                classes=classes, matrix=matrix)


def evaluate(results):
    ok = [r for r in results if "error" not in r]
    rows = [r for r in ok if r["team"]]
    controls = [r for r in ok if not r["team"]]
    latency = sorted(r["elapsed_ms"] for r in ok)
    summary = dict(total=len(results), errors=len(results)-len(ok), labeled=len(rows),
                   joint=sum(map(correct, rows)), controls=len(controls),
                   controls_review=sum(r["status"] == "review" for r in controls),
                   controls_unclear=sum(r["clarity"] == "unclear" for r in controls),
                   latency_ms={str(p): latency[ceil(len(ok)*p/100)-1] for p in (50,95) if ok})
    for key, labels in AXES.items():
        summary[key] = metrics(rows, key, labels)
    summary["status"] = {}
    for status in ("high", "confirm", "review"):
        group = [r for r in rows if r["status"] == status]
        summary["status"][status] = dict(n=len(group), joint=sum(map(correct, group)))
    for flag, kinds in (("requires_head_review", {"new_feature", "change_request"}),
                        ("requires_approval", {"new_feature", "change_request", "access", "provisioning"})):
        summary[flag] = dict(missed=sum(r["request_kind"] in kinds and not r[flag] for r in rows),
                             extra=sum(r["request_kind"] not in kinds and r[flag] for r in rows))
    return summary


def main():
    run = json.loads((OUT / "predictions.json").read_text())
    if run["dataset_sha256"] != hashlib.sha256(DATA.read_bytes()).hexdigest():
        raise ValueError("Versi dataset berbeda dari hasil batch")
    results = run["results"]
    if [r["id"] for r in results] != [r["id"] for r in dataset()]:
        raise ValueError("Daftar tiket tidak cocok")
    summary = evaluate(results)
    (OUT / "metrics.json").write_text(json.dumps(summary, indent=2) + "\n")
    source = {r["id"]: r for r in dataset()}
    fields = ["id", "title", "description", "team", "team_pred", "team_confidence",
              "request_kind", "request_kind_pred", "request_kind_confidence",
              "status", "clarity", "requires_approval", "requires_head_review", "elapsed_ms", "error", "outcome"]
    with (OUT / "review.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f, fields, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for r in results:
            if "error" in r:
                outcome = "error"
            elif not r["team"]:
                outcome = "control_review" if r["status"] == "review" else "control_missed"
            else:
                outcome = "correct" if correct(r) else "incorrect"
            writer.writerow({**source[r["id"]], **r, "outcome": outcome})


if __name__ == "__main__":
    main()
