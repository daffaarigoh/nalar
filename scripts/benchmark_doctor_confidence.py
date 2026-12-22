"""Re-run the fixed 30 public identities without storing names in the report."""
import argparse
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from medika.config import Settings
from medika.directory import EntityDirectory, extract_doctor_core_tokens, _atomic_write_json
from medika.doctors import doctor_assessment

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "docs/benchmarks/dokter-30-publik-2026-12-15.json"
FIXTURE = ROOT / "data/benchmarks/dokter-faskes-20-v1.json"


def checked_cases(additional):
    cases = [r["input"] for r in json.loads(FIXTURE.read_text())["cases"][:10]]
    cases.extend(json.loads(additional.read_text()))
    old = json.loads(BASE.read_text())["cases"]
    if len(cases) != 30 or len(old) != 30 or len({x["name_hash"] for x in old}) != 30:
        raise ValueError("Expected 30 distinct sample identities")
    for case, previous in zip(cases, old):
        name = " ".join(extract_doctor_core_tokens(case["doctor"]))
        if (hashlib.sha256(name.encode()).hexdigest() != previous["name_hash"]
                or any(case[k] != previous[k] for k in ("facility", "city"))):
            raise ValueError(f"Identity differs at case {previous['id']}")
    return list(zip(cases, old))


def evaluate(directory, case, previous):
    lookup = directory.verify({"doctor_name": case["doctor"], "facility_name": case["facility"],
                               "facility_city": case["city"]}, provider="web_search")
    record = lookup.get("doctor_matched_record") or {}
    assessment = doctor_assessment(lookup, case["doctor"], case["facility"])
    row = {k: previous[k] for k in ("id", "facility", "city", "name_hash")}
    row.update(previous=previous["status"], status=lookup["doctor_lookup_status"],
               incomplete=lookup["doctor_search_incomplete"], source=record.get("source_domain"),
               structure=record.get("evidence_structure"), provider=lookup["doctor_lookup_provider"],
               attempts=[[a.get("phase"), a.get("status")] for a in lookup["doctor_lookup_attempts"]],
               confidence=assessment["confidence"], label=assessment["assessment"],
               points=assessment["points"] if assessment["confidence"] is not None else None)
    for key in ("facility_matched", "location_status", "specialty_status", "source_stale",
                "page_status", "evidence_level"):
        row[key] = record.get(key)
    return row


def run(additional, output):
    if output.exists():
        raise FileExistsError(output)
    cases = checked_cases(additional)
    report = {"complete": False, "baseline": BASE.name, "started": datetime.now(timezone.utc).isoformat(),
              "method": "30 identitas dan urutan sama. Lisa tanpa Google Places, indeks sementara baru. "
                        "Persentase menunjukkan kekuatan bukti dokter. N/A tidak dinilai.", "cases": []}
    with TemporaryDirectory() as tmp:
        settings = Settings.load()
        settings.runtime = Path(tmp)
        settings.directory_fallback = "none"
        directory = EntityDirectory(settings)
        try:
            if not settings.live_directory or not directory.web_search_adapter.check_health():
                raise RuntimeError("Lisa unavailable")
            for case, previous in cases:
                row = evaluate(directory, case, previous)
                report["cases"].append(row)
                report["counts"] = dict(Counter(a["label"] for a in report["cases"]))
                report["distribution"] = dict(Counter(
                    str(a["confidence"]) if a["confidence"] is not None else "N/A" for a in report["cases"]))
                report["complete"] = len(report["cases"]) == len(cases)
                _atomic_write_json(output, report)
                print(row["id"], row["label"], flush=True)
        finally:
            directory.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--additional", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.additional, args.output)
