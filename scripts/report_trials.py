"""Build the dashboard snapshot from synthetic benchmarks only."""
import csv
import json
from collections import Counter

from medika.config import ROOT
from scripts.benchmark_helpdesk import AXES, dataset
from scripts.evaluate_helpdesk import correct, metrics
from scripts.helpdesk_trials import OUT, SOURCE


def summarize(rows):
    valid = [r for r in rows if not r.get("error")]
    high = [r for r in valid if r.get("status") == "high"]
    approval = {"new_feature", "change_request", "access", "provisioning"}
    stats = dict(total=len(rows), errors=len(rows)-len(valid), joint=sum(map(correct, valid)),
                 high=len(high), high_correct=sum(map(correct, high)),
                 missed=sum(r["request_kind"] in approval and r["request_kind_pred"] not in approval for r in valid),
                 extra=sum(r["request_kind"] not in approval and r["request_kind_pred"] in approval for r in valid),
                 statuses=Counter(r.get("status", "unrated") for r in valid))
    for key, labels in AXES.items():
        stats[key] = metrics(valid, key, labels)
    return stats


def build():
    tickets = dataset(SOURCE)
    report = {"tickets": tickets, "models": {},
              "shadow": json.loads((OUT.parent / "shadow.json").read_text())}
    for mode in ("original", "candidate", "qwen"):
        run = json.loads((OUT / (mode+".json")).read_text())
        rows = run["results"]
        if len(rows) != len(tickets):
            raise ValueError("Batch tidak lengkap")
        for r, t in zip(rows, tickets):
            if any(r[k] != t[k] for k in ("id", *AXES)):
                raise ValueError("Acuan tidak cocok")
            r["split"] = t["split"]
            if mode != "qwen" and r.get("status") in ("high", "confirm"):
                threshold = .95 if mode == "candidate" else .90
                r["status"] = "high" if min(r[k+"_confidence"] for k in AXES) >= threshold else "confirm"
        for split in ("test", "dev"):
            run[split] = summarize([r for r in rows if r["split"] == split])
        report["models"][mode] = run
    return report


if __name__ == "__main__":
    report = build()
    for mode, run in report["models"].items():
        print(mode, run["seconds"], {k:v for k,v in run["test"].items() if k not in AXES})
        for k in AXES:
            m = run["test"][k]
            print(k, m["correct"], m["macro_f1"])
    (ROOT / "static/evaluation.json").write_text(json.dumps(report, separators=(",", ":"))+"\n")
    with (OUT / "comparison.csv").open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow([*report["tickets"][0], *[m+"_"+k for m in report["models"] for k in (*AXES, "error")]])
        for i, t in enumerate(report["tickets"]):
            writer.writerow([*t.values(), *[m["results"][i].get(k, "") for m in report["models"].values()
                                            for k in ("team_pred", "request_kind_pred", "error")]])
