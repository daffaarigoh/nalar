"""Compare Lisa alone with Lisa → Google Places using shared public responses."""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import random
import sys
import time
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from medika.config import Settings
from medika.directory import EntityDirectory, _atomic_write_json

class SharedResponses:
    """Capture a public lookup once and replay it for the paired comparison."""

    def __init__(self, adapter):
        self.adapter = adapter
        self.cache = {}
        self.replayed_ms = 0.0

    def is_configured(self):
        return self.adapter.is_configured()

    def lookup(self, name, city):
        key = (name, city)
        if key not in self.cache:
            started = time.monotonic()
            result = self.adapter.lookup(name, city)
            self.cache[key] = (copy.deepcopy(result), (time.monotonic()-started)*1000)
        else:
            self.replayed_ms += self.cache[key][1]
        return copy.deepcopy(self.cache[key][0])

    def close(self):
        pass  # The owning directory closes the real client at the end.


def _evaluate_case(expected, status):
    if status in {"lookup_error", "quota_exceeded", "out_of_scope"}:
        return "service_or_scope_unavailable"
    if expected == "match":
        return {"matched_live": "matched", "matched_region": "partial",
                "matched_name_only": "partial", "reference_conflict": "wrong_location"}.get(status, "not_retrieved")
    if status in {"matched_live", "matched_region"}:
        return "wrong_full_match"
    if status in {"matched_name_only", "reference_conflict", "city_mismatch"}:
        if expected == "reject":
            return "wrong_partial_reference"
        return "conflict_detected" if status in {"reference_conflict", "city_mismatch"} else "location_unconfirmed"
    return "not_retrieved"


def run_paired_benchmark(dataset_path, *, settings=None, delay=1.05, progress=False, allow_controls=False, checkpoint=None):
    dataset_bytes = Path(dataset_path).read_bytes()
    dataset = json.loads(dataset_bytes)
    cases = dataset["cases"]
    allowed = {"match", "conflict", "reject"} if allow_controls else {"match"}
    if (not cases or len({c['id'] for c in cases}) != len(cases)
            or any(c.get("expected") not in allowed for c in cases)):
        raise ValueError("Paired benchmark requires unique cases and explicit expected outcomes")
    base = settings or Settings.load()
    common = replace(base, live_directory=True, directory_scope="indonesia",
                     default_search_provider="web_search", directory_fallback="google_places")
    hybrid = EntityDirectory(common)
    google = SharedResponses(hybrid.google_adapter)
    web = SharedResponses(hybrid.web_search_adapter)
    actual_google, actual_web = hybrid.google_adapter, hybrid.web_search_adapter
    hybrid.google_adapter, hybrid.web_search_adapter = google, web
    primary = EntityDirectory(replace(common, directory_fallback="none"),
                              google_adapter=google, web_search_adapter=web)
    configured = {p: hybrid.is_provider_configured(p) for p in ("google_places", "web_search")}
    order = list(cases)
    random.Random(20261209).shuffle(order)
    report = {"benchmark": dataset["version"], "dataset_sha256": hashlib.sha256(dataset_bytes).hexdigest(),
              "started_at": datetime.now(timezone.utc).isoformat(), "case_count": len(cases),
              "configured": configured, "case_order": [c["id"] for c in order],
              "fallback_chain": hybrid.facility_chain(),
              "method": "Paired test: primary alone vs primary plus fallback. Public responses captured once per case and reused.",
              "latency_method": "Measured evaluation time plus captured network time for replayed calls; not a throughput benchmark.",
              "limitations": dataset.get("limitations", []) + [
                  "Positive cases measure name/city retrieval; synthetic controls do not estimate population false-positive rates.",
                  "Search matches do not verify facility licensing or document authenticity.",
                  "Results with service errors must not be counted as successful negative verification."],
              "results": [], "summaries": {}, "complete": False}
    try:
        for case in order:
            if delay:
                time.sleep(max(0, delay))
            fields = {"facility_name": case["facility_name"], "facility_city": case["city"]}
            paired = {**case}
            for mode, directory in (("primary", primary), ("hybrid", hybrid)):
                google.replayed_ms = web.replayed_ms = 0.0
                started = time.monotonic()
                result = directory.verify(fields)
                actual_ms = (time.monotonic()-started)*1000
                replayed_ms = google.replayed_ms + web.replayed_ms
                record = result.get("matched_record") or {}
                paired[mode] = {"status": result["facility_status"], "source": result.get("lookup_provider"),
                                "evaluation": _evaluate_case(case["expected"], result["facility_status"]),
                                "matched_name": record.get("official_name"), "matched_city": record.get("city"),
                                "matched_address": record.get("address"),
                                "elapsed_ms": round(actual_ms+replayed_ms),
                                "measured_incremental_ms": round(actual_ms), "replayed_network_ms": round(replayed_ms),
                                "attempts": result.get("lookup_attempts", [])}
            report["results"].append(paired)
            if checkpoint is not None:
                checkpoint(report)
            if progress:
                print(f"{len(report['results'])}/{len(cases)} {case['id']}: utama={paired['primary']['status']}, hybrid={paired['hybrid']['status']}", flush=True)
        report["results"].sort(key=lambda r: r["id"])
        for mode in ("primary", "hybrid"):
            rows = report["results"]
            latencies = sorted(r[mode]["elapsed_ms"] for r in rows)
            groups = {}
            for kind in sorted({r["type"] for r in rows}):
                subset = [r for r in rows if r["type"] == kind and r["expected"] == "match"]
                if subset:
                    groups[kind] = {"total": len(subset), "matched_live": sum(r[mode]["status"] == "matched_live" for r in subset)}
            report["summaries"][mode] = {
                "statuses": dict(Counter(r[mode]["status"] for r in rows)), "by_type": groups,
                "matched_live": sum(r[mode]["status"] == "matched_live" for r in rows), "total": len(rows),
                "mean_ms": round(sum(latencies)/len(latencies)), "p95_ms": latencies[max(0, int(len(latencies)*.95+.999)-1)],
                "mean_replayed_network_ms": round(sum(r[mode]["replayed_network_ms"] for r in rows)/len(rows)),
                "mean_of_type_match_rates": round(sum(v["matched_live"]/v["total"] for v in groups.values())/len(groups), 4) if groups else None,
                "by_expectation": {expected: {"total": sum(r["expected"] == expected for r in rows),
                    "evaluations": dict(Counter(r[mode]["evaluation"] for r in rows if r["expected"] == expected))}
                    for expected in sorted({r["expected"] for r in rows})},
            }
        report["rescued_ids"] = [r["id"] for r in report["results"] if r["expected"] == "match" and r["primary"]["status"] != "matched_live" and r["hybrid"]["status"] == "matched_live"]
        report["new_wrong_full_match_ids"] = [r["id"] for r in report["results"] if r["expected"] != "match"
            and r["primary"]["evaluation"] != "wrong_full_match" and r["hybrid"]["evaluation"] == "wrong_full_match"]
        report["shared_actual_requests"] = {"google_places": len(google.cache), "web_search": len(web.cache)}
        report["completed_at"] = datetime.now(timezone.utc).isoformat()
        report["complete"] = True
        return report
    finally:
        hybrid.close()
        primary.close()
        actual_google.close()
        actual_web.close()


def write_comparison_csv(report, path):
    fields = ["id", "facility_name", "city", "expected", "primary_status", "hybrid_status",
              "primary_evaluation", "hybrid_evaluation", "primary_ms", "hybrid_ms", "attempts"]
    with Path(path).open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in report["results"]:
            writer.writerow({**{k: row[k] for k in fields[:4]},
                **{f"{m}_status": row[m]["status"] for m in ("primary", "hybrid")},
                **{f"{m}_evaluation": row[m]["evaluation"] for m in ("primary", "hybrid")},
                **{f"{m}_ms": row[m]["elapsed_ms"] for m in ("primary", "hybrid")},
                "attempts": json.dumps(row["hybrid"]["attempts"], ensure_ascii=False)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("compare",), default="compare")
    parser.add_argument("--delay", type=float, default=1.05)
    parser.add_argument("--output-json", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, default=ROOT / "data/benchmarks/jabodetabek-40-v1.json")
    parser.add_argument("--output-csv", type=Path)
    parser.add_argument("--allow-controls", action="store_true")
    args = parser.parse_args()
    report = run_paired_benchmark(args.dataset, delay=max(0, args.delay), progress=True,
        allow_controls=args.allow_controls, checkpoint=lambda state: _atomic_write_json(args.output_json, state))
    _atomic_write_json(args.output_json, report)
    if args.output_csv:
        write_comparison_csv(report, args.output_csv)
    print(json.dumps(report["summaries"], ensure_ascii=False))


if __name__ == "__main__":
    main()
