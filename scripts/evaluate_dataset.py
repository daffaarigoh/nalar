"""Evaluate Medika vision + multi-decision boolean pipeline on the synthetic dataset."""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import replace
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from medika.analysis import POLICY_VERSION
from medika.config import Settings
from medika.directory import EntityDirectory
from medika.documents import DocumentReader, inspect_document
from medika.ocr import IndependentOCR
from medika.provider import PROMPT_VERSION, ProviderError, ProviderRegistry
from medika.detector import LocalAIDetector
from medika.verifier import evaluate_prepared_document


def load_samples(dataset_dir: Path, limit: int | None = None) -> list[dict[str, Any]]:
    meta_path = dataset_dir / "annotations" / "metadata.jsonl"
    rows = [json.loads(line) for line in meta_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if limit is None or limit >= len(rows):
        return rows
    if limit < 1:
        return []
    # Stratified pick: half valid, half spread evenly across anomaly categories.
    valid_rows = [r for r in rows if r["label"] == "valid"]
    by_anom: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row["label"] == "invalid":
            by_anom[row["anomaly_type"]].append(row)

    picked: list[dict[str, Any]] = []
    categories = sorted(by_anom.keys())
    if not categories:
        return valid_rows[:limit]
    target_valid = min(len(valid_rows), max(1, limit // 2))
    valid_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in valid_rows:
        valid_groups[row.get("template_type", "other")].append(row)
    while len(picked) < target_valid and any(valid_groups.values()):
        for group in sorted(valid_groups):
            if valid_groups[group] and len(picked) < target_valid:
                picked.append(valid_groups[group].pop(0))
    idx = 0
    while len(picked) < limit and any(by_anom.values()):
        cat = categories[idx % len(categories)]
        if by_anom[cat]:
            # Prefer non-missing_sip first when subsampling so mandatory field test stays informative.
            non_sip = next((i for i, item in enumerate(by_anom[cat]) if item["anomaly_detail"] != "missing_sip"), 0)
            picked.append(by_anom[cat].pop(non_sip))
        idx += 1
    return picked[:limit]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-dir", type=Path, default=ROOT / "Dataset/dataset")
    parser.add_argument("--limit", type=int, default=None, help="Stratified subsample size")
    parser.add_argument("--model-profile", choices=["qwen-38"], default="qwen-38", help="Server model profile to evaluate")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON report path")
    parser.add_argument("--offline-directory", action="store_true", help="Use existing directory references without new location requests")
    args = parser.parse_args()

    if args.output:
        args.output = args.output.resolve()
        if args.output.is_relative_to(ROOT) and not any(args.output.is_relative_to(ROOT / directory)
                for directory in ("Dataset", "runtime", "artifacts")):
            raise ValueError("Laporan evaluasi harus berada di penyimpanan privat.")

    settings = Settings.load()
    if args.offline_directory:
        settings = replace(settings, live_directory=False)
    registry = ProviderRegistry.from_settings(settings)
    provider = registry.get(args.model_profile)
    health = provider.check()
    if not health["ready"]:
        raise SystemExit(f"Provider {args.model_profile} belum siap: {health.get('message')}")

    reader = DocumentReader()
    directory = EntityDirectory(settings)
    detector = LocalAIDetector(settings)
    ocr = IndependentOCR(settings)
    samples = load_samples(args.dataset_dir, args.limit)
    results: list[dict[str, Any]] = []
    latencies: list[float] = []

    tp = tn = fp = fn = errors = 0
    by_category: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "correct": 0, "error": 0})
    by_detail: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "correct": 0, "error": 0})

    for index, sample in enumerate(samples, start=1):
        img_path = args.dataset_dir / sample["image_path"]
        data = img_path.read_bytes()
        # New datasets label the business decision separately from synthetic origin.
        expected = sample.get("expected_pass", sample.get("label") == "valid")
        if type(expected) is not bool:
            raise ValueError("expected_pass harus boolean")
        # Note: missing_sip is intentionally excluded from baseline rules until SIP check is enabled.
        sip_excluded = sample.get("anomaly_detail") == "missing_sip"
        started = time.perf_counter()
        try:
            doc = inspect_document(data, settings)
            prepared = reader.read(data, doc)
            decision, metrics = evaluate_prepared_document(prepared, provider, directory, detector=detector, ocr=ocr)
            elapsed = round(time.perf_counter() - started, 3)
            latencies.append(elapsed)
            predicted = bool(decision["passed"])
            correct = predicted == expected
            if expected and predicted:
                tp += 1
            elif (not expected) and (not predicted):
                tn += 1
            elif (not expected) and predicted:
                fp += 1
            else:
                fn += 1

            cat_key = "valid" if expected else sample["anomaly_type"]
            det_key = "valid" if expected else sample["anomaly_detail"]
            by_category[cat_key]["total"] += 1
            by_detail[det_key]["total"] += 1
            if correct:
                by_category[cat_key]["correct"] += 1
                by_detail[det_key]["correct"] += 1

            row_out = {
                "id": sample["id"],
                "expected": expected,
                "predicted": predicted,
                "correct": correct,
                "reason_correct": (set(sample["expected_failed_checks"]) == set(decision["failed_checks"]))
                                  if "expected_failed_checks" in sample else None,
                "ai_detection": decision.get("verification_signals", {}).get("ai_detection"),
                "score": decision.get("score"),
                "threshold": decision.get("threshold"),
                "hard_gates_passed": decision.get("hard_gates_passed"),
                "failed_hard_gates": decision.get("failed_hard_gates", []),
                "partial_checks": decision.get("partial_checks", []),
                "sip_excluded_from_rules": sip_excluded,
                "anomaly_type": sample["anomaly_type"],
                "anomaly_detail": sample["anomaly_detail"],
                "template_type": sample["template_type"],
                "capture_condition": sample["capture_condition"],
                "passed_count": decision["passed_count"],
                "total_checks": decision["total_checks"],
                "failed_checks": decision["failed_checks"],
                "elapsed_s": elapsed,
                "metrics": metrics,
            }
            results.append(row_out)
            print(
                f"[{index}/{len(samples)}] {sample['id']} ({det_key}): expected={expected} pred={predicted} "
                f"score={decision.get('score')} failed={decision['failed_checks']} ({elapsed}s)",
                flush=True,
            )
        except (ProviderError, Exception) as exc:
            elapsed = round(time.perf_counter() - started, 3)
            errors += 1
            cat_key = "valid" if expected else sample["anomaly_type"]
            det_key = "valid" if expected else sample["anomaly_detail"]
            by_category[cat_key]["total"] += 1
            by_category[cat_key]["error"] += 1
            by_detail[det_key]["total"] += 1
            by_detail[det_key]["error"] += 1
            results.append({
                "id": sample["id"],
                "expected": expected,
                "predicted": None,
                "correct": False,
                "error": str(exc),
                "anomaly_type": sample["anomaly_type"],
                "anomaly_detail": sample["anomaly_detail"],
                "elapsed_s": elapsed,
            })
            print(f"[{index}/{len(samples)}] {sample['id']}: ERROR {exc}", flush=True)

    evaluated = tp + tn + fp + fn
    sorted_lat = sorted(latencies)
    report = {
        "model_profile": args.model_profile,
        "model": provider.model,
        "policy_version": POLICY_VERSION,
        "prompt_version": PROMPT_VERSION,
        "total_samples": len(samples),
        "evaluated": evaluated,
        "errors": errors,
        "processing_success_rate": round(evaluated / len(samples), 4) if samples else 0.0,
        "decision_accuracy_including_errors": round((tp + tn) / len(samples), 4) if samples else 0.0,
        "positive_class": "pass",
        "label_scope": "Existing business labels are not AI-origin labels or proof of authenticity.",
        "ai_detector": detector.public(),
        "reason_accuracy": (
            sum(r["reason_correct"] for r in results if r.get("reason_correct") is not None)
            / sum(r.get("reason_correct") is not None for r in results)
        ) if any(r.get("reason_correct") is not None for r in results) else None,
        "confusion_matrix": {"tp": tp, "tn": tn, "fp": fp, "fn": fn},
        "accuracy": round((tp + tn) / evaluated, 4) if evaluated else 0.0,
        "precision": round(tp / (tp + fp), 4) if (tp + fp) else 0.0,
        "recall": round(tp / (tp + fn), 4) if (tp + fn) else 0.0,
        "latency_s": {
            "p50": sorted_lat[(len(sorted_lat) - 1) // 2] if sorted_lat else None,
            "p95": sorted_lat[min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))] if sorted_lat else None,
        },
        "by_category": dict(by_category),
        "by_detail": dict(by_detail),
        "misclassified": [r for r in results if not r["correct"]],
        "results": results,
    }
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        args.output.chmod(0o600)

    print("\n=== SUMMARY ===", flush=True)
    print(json.dumps({
        "model": report["model"],
        "accuracy": report["accuracy"],
        "confusion_matrix": report["confusion_matrix"],
        "errors": report["errors"],
        "latency_s": report["latency_s"],
        "by_category": report["by_category"],
    }, indent=2, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
