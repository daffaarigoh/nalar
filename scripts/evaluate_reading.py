"""Measure independent OCR against existing field annotations; output aggregates only.

This measures reading agreement, never document authenticity or AI provenance.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from medika.config import Settings
from medika.documents import DocumentReader, inspect_document
from medika.ocr import IndependentOCR


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-dir", type=Path, default=ROOT / "Dataset/dataset")
    parser.add_argument("--label", choices=["valid", "invalid", "all"], default="valid")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    base = args.dataset_dir.resolve()
    rows = [json.loads(line) for line in (base / "annotations/metadata.jsonl").open() if line.strip()]
    selected = [row for row in rows if args.label == "all" or row.get("label") == args.label]
    if args.limit is not None:
        selected = selected[:max(0, args.limit)]
    settings = Settings(independent_ocr_enabled=True)
    reader, ocr = DocumentReader(), IndependentOCR(settings)
    totals, groups = Counter(), defaultdict(Counter)
    for index, row in enumerate(selected, 1):
        try:
            path = (base / row["image_path"]).resolve()
            if not path.is_relative_to(base):
                raise ValueError("Outside dataset")
            data = path.read_bytes()
            prepared = reader.read(data, inspect_document(data, settings))
            fields = {key: row.get(source) for key, source in [("patient_name", "patient_name"), ("issue_date", "issue_date"),
                       ("rest_start", "start_date"), ("rest_end", "end_date")]}
            result = ocr.crosscheck(prepared, fields, {key: {"source": "transcription"} for key in fields}, [1])
            totals["documents"] += 1
            totals["all_critical_supported"] += not result["failed_fields"]
            totals["blocking_documents"] += bool(result["blocking_fields"])
            group = groups[row.get("template_type", "other")]
            group["documents"] += 1
            group["all_critical_supported"] += not result["failed_fields"]
            group["blocking_documents"] += bool(result["blocking_fields"])
            for key, finding in result["fields"].items():
                totals[key + "_" + finding["status"]] += 1
        except Exception:
            totals["processing_errors"] += 1
        if index % 20 == 0:
            print(json.dumps({"processed": index, "blocking_documents": totals["blocking_documents"]}), flush=True)
    report = {"scope": "OCR agreement with existing annotations; not authenticity or AI detection accuracy",
              "ocr": ocr.public(), "total_selected": len(selected), "totals": dict(totals),
              "by_template": {key: dict(value) for key, value in groups.items()}}
    if args.output:
        destination = args.output.resolve()
        if destination.is_relative_to(ROOT) and not any(destination.is_relative_to(ROOT / directory)
                for directory in ("Dataset", "runtime", "artifacts")):
            raise ValueError("Laporan evaluasi harus berada di penyimpanan privat.")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, indent=2) + "\n")
        destination.chmod(0o600)
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
