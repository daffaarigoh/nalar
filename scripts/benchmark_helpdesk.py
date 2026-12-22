"""Run only the project's synthetic tickets. Reference labels stay local."""
import csv
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException

from medika.config import ROOT, Settings
from medika.helpdesk import Helpdesk, KINDS, QUESTIONS, TEAMS, Ticket

DATA = ROOT / "data/benchmarks/helpdesk-v1.csv"
OUT = ROOT / "docs/benchmarks/helpdesk-v1"
AXES = {"team": TEAMS, "request_kind": KINDS}


def dataset(path=DATA):
    with path.open(encoding="utf8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        if (r["team"] or r["request_kind"]) and not all(r[k] in opts for k, opts in AXES.items()):
            raise ValueError(r["id"])
        Ticket(title=r["title"], description=r["description"])
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError("Duplicate ID")
    return rows


def predict(service, row):
    result = {"id": row["id"], **{k: row[k] for k in AXES}}
    try:
        answer = service.classify(Ticket(title=row["title"], description=row["description"]))
    except HTTPException as exc:
        return dict(result, error=exc.status_code)
    for k, options in AXES.items():
        item = answer[k]
        names = {v.split(" — ")[0]: code for code, v in options.items()}
        result[k + "_pred"] = item["code"]
        result[k + "_confidence"] = item["confidence"]
        result[k + "_alternatives"] = [names[a["name"]] for a in item["alternatives"]]
    return dict(result, **{k: answer[k] for k in ("status", "clarity", "elapsed_ms", "requires_approval", "requires_head_review")})


def main():
    rows = dataset()
    service = Helpdesk(Settings.load().decision_url)
    if not service.url:
        raise SystemExit("MEDIKA_DECISION_URL belum tersedia")
    OUT.mkdir(parents=True, exist_ok=True)
    run = dict(started=datetime.now(timezone.utc).isoformat(),
               dataset_sha256=hashlib.sha256(DATA.read_bytes()).hexdigest(),
               questions_sha256=hashlib.sha256(json.dumps(QUESTIONS, sort_keys=True).encode()).hexdigest())
    with ThreadPoolExecutor(2) as pool:
        run["results"] = list(pool.map(lambda row: predict(service, row), rows))
    run["finished"] = datetime.now(timezone.utc).isoformat()
    path = OUT / "predictions.json"
    if all("error" in r for r in run["results"]):
        raise SystemExit("Semua request gagal, HTTP " + str(run["results"][0]["error"]))
    path.write_text(json.dumps(run, indent=2) + "\n")
    print(path)


if __name__ == "__main__":
    main()
