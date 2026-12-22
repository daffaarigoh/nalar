"""Prepare provenance labels and evaluate AI integrity locally, with aggregates only on stdout."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from medika.config import Settings
from medika.detector import LocalAIDetector
from medika.documents import DocumentReader, inspect_document
from medika.evaluation import prepare_manifest, write_private


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-dir", type=Path, default=ROOT / "Dataset/dataset")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/integrity/report.json")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    dataset = args.dataset_dir.resolve()
    rows, inventory = prepare_manifest(dataset)
    write_private(dataset / "integrity_manifest.jsonl", rows, jsonl=True)
    if args.prepare_only:
        write_private(args.output, inventory)
        print(json.dumps(inventory))
        return
    settings = Settings.load()
    detector, reader = LocalAIDetector(settings), DocumentReader()
    if not detector.enabled:
        raise SystemExit("Detektor harus aktif dalam konfigurasi server untuk evaluasi ini.")
    results, totals = [], Counter()
    selected = rows if args.limit is None else rows[:max(0, args.limit)]
    for index, row in enumerate(selected, 1):
        try:
            path = (dataset / row["image_path"]).resolve()
            if not path.is_relative_to(dataset):
                raise ValueError("Image outside dataset")
            data = path.read_bytes()
            prepared = reader.read(data, inspect_document(data, settings))
            result = detector.analyze(prepared)
            flagged = result["score"] >= result["threshold"]
            origin = row["image_origin"]
            totals[origin + "_evaluated"] += 1
            totals[origin + "_flagged"] += flagged
            results.append({"sample_id": row["sample_id"], "group_id": row["group_id"], "split": row["split"],
                            "image_origin": origin, "ai_generated": row["ai_generated"],
                            "score": result["score"], "threshold_exceeded": flagged,
                            "views": sum(page["region_count"] for page in result["pages"]),
                            "peak_region_score": max(page["peak_region_score"] for page in result["pages"]),
                            "coverage_complete": all(page["coverage_fraction"] == 1 for page in result["pages"]),
                            "quality_precheck_readable": prepared.signals["quality"]["readable"]})
        except Exception as exc:
            totals["processing_errors"] += 1
            results.append({"sample_id": row["sample_id"], "error_type": type(exc).__name__})
        if index % 20 == 0:
            print(json.dumps({"processed": index, "selected": len(selected), "processing_errors": totals["processing_errors"]}), flush=True)
    count = totals["script_rendered_evaluated"]
    report = {"inventory": inventory, "detector": detector.public(), "totals": dict(totals),
              "script_rendered_observed_false_alarm_rate": totals["script_rendered_flagged"] / count if count else None,
              "generative_ai_detection_rate": None, "configuration_changed": False,
              "scope": "Local AI-image screening only; administrative labels are separate. Scraped images have unknown pixel-generation origin. No verified generative-AI positives are available, so threshold fitting and production accuracy claims are not supported.",
              "results": results}
    write_private(args.output, report)
    print(json.dumps({key: value for key, value in report.items() if key != "results"}), flush=True)


if __name__ == "__main__":
    main()
