"""Run the public 20-case fixture via Lisa, without production cache or paid fallback."""
import json
from collections import Counter
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from medika.config import Settings
from medika.directory import EntityDirectory, _atomic_write_json


def run(output):
    fixture = Path(__file__).resolve().parents[1] / "data/benchmarks/dokter-faskes-20-v1.json"
    data = json.loads(fixture.read_text())
    report = {"dataset": data["dataset_id"], "started": datetime.now(timezone.utc).isoformat(),
              "mode": "Lisa only, parallel lookups, serialized Lisa requests, fresh index", "cases": [], "complete": False}
    with TemporaryDirectory() as root:
        settings = Settings.load()
        settings.runtime = Path(root)
        settings.directory_fallback = "none"
        directory = EntityDirectory(settings)
        try:
            if not settings.live_directory or not directory.web_search_adapter.check_health():
                raise RuntimeError("Lisa unavailable")
            for case in data["cases"]:
                values = case["input"]
                start = time.monotonic()
                result = directory.verify({"doctor_name": values["doctor"], "facility_name": values["facility"],
                                           "facility_city": values["city"]}, provider="web_search")
                attempts = result["doctor_lookup_attempts"]
                record = result.get("doctor_matched_record") or {}
                row = {"id": case["id"], "scenario": case["scenario"], "status": result["doctor_lookup_status"],
                       "facility": result["facility_status"], "incomplete": result["doctor_search_incomplete"],
                       "facility_attempts": [a.get("status") for a in result["lookup_attempts"]],
                       "requests": [{"phase": a.get("phase"), "elapsed_ms": a.get("elapsed_ms"),
                                     "queue_ms": a.get("queue_ms"), "budget_ms": a.get("read_budget_ms")} for a in attempts if "elapsed_ms" in a],
                       "phases": [[a.get("phase"), a.get("status")] for a in attempts],
                       "structure": record.get("evidence_structure"), "elapsed_ms": round(1000*(time.monotonic()-start))}
                report["cases"].append(row)
                _atomic_write_json(output, report)
                print(row["id"], row["status"], flush=True)
        finally:
            directory.close()
    for group, positive in (("positive", True), ("other", False)):
        rows = [r for r in report["cases"] if (r["scenario"] == "positive") == positive]
        report[group] = {"counts": dict(Counter(r["status"] for r in rows)),
                         "incomplete": sum(r["incomplete"] for r in rows)}
        for status in ("read_timeout", "queue_timeout", "budget_exhausted"):
            report[group][status] = sum(any(s == status for _, s in r["phases"]) for r in rows)
    report["complete"] = True
    _atomic_write_json(output, report)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    run(parser.parse_args().output)
