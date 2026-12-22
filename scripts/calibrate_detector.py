"""Evaluate AI thresholds on labeled private files without exporting identities or text.

JSONL rows: image_path (relative), ai_generated (bool), group_id (original document),
split (calibration/test). Both classes are required in each split. The report is
advisory and never modifies server configuration or uploads any image.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import hashlib
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from medika.config import Settings
from medika.detector import LocalAIDetector
from medika.documents import DocumentReader, inspect_document
from medika.evaluation import write_private


def metrics(rows, threshold):
    real = [r for r in rows if not r["ai_generated"]]
    ai = [r for r in rows if r["ai_generated"]]
    fp = sum(r["score"] >= threshold for r in real)
    tp = sum(r["score"] >= threshold for r in ai)
    return {"real_count": len(real), "ai_count": len(ai), "real_flagged": fp, "ai_detected": tp,
            "false_positive_rate": fp / len(real) if real else None,
            "detection_rate": tp / len(ai) if ai else None}


def validate_rows(rows):
    groups = {}
    for row in rows:
        if type(row.get("ai_generated")) is not bool or row.get("split") not in {"calibration", "test"} or not row.get("group_id"):
            raise ValueError("Setiap baris wajib memiliki label AI boolean, group_id, dan split calibration/test.")
        group = row["group_id"]
        if group in groups and groups[group] != row["split"]:
            raise ValueError("Dokumen asal yang sama tidak boleh muncul pada calibration dan test.")
        groups[group] = row["split"]
    for split in ("calibration", "test"):
        if {r["ai_generated"] for r in rows if r["split"] == split} != {True, False}:
            raise ValueError("Setiap split wajib memuat contoh asli dan contoh AI berlabel.")
    for row in rows:
        expected_origins = {"generative_ai"} if row["ai_generated"] else {"script_rendered", "verified_non_ai"}
        if row.get("image_origin") not in expected_origins or row.get("provenance_verified") is not True:
            raise ValueError("Asal piksel harus terverifikasi: generative_ai untuk positif, script_rendered/verified_non_ai untuk negatif. Scraping dan kode buatan AI bukan label positif.")


def choose_threshold(rows, max_fpr):
    # Fit only on the calibration split. Never use test results to select a threshold.
    candidates = [n / 1000 for n in range(1, 1001)]
    feasible = [t for t in candidates if metrics(rows, t)["false_positive_rate"] <= max_fpr]
    if not feasible:
        raise ValueError("Tidak ada ambang yang memenuhi batas salah deteksi pada data kalibrasi.")
    return min(feasible)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--max-false-positive-rate", type=float, default=.01)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 0 <= args.max_false_positive_rate < 1:
        parser.error("Batas salah deteksi harus berada antara 0 dan kurang dari 1.")
    rows = [json.loads(line) for line in args.manifest.read_text().splitlines() if line.strip()]
    validate_rows(rows)
    settings = Settings.load()
    detector, reader = LocalAIDetector(settings), DocumentReader()
    if not detector.enabled:
        raise SystemExit("Aktifkan detektor di konfigurasi server sebelum kalibrasi.")
    base = args.manifest.resolve().parent
    scored = []
    file_splits = {}
    for row in rows:
        path = (base / row["image_path"]).resolve()
        if not path.is_relative_to(base):
            raise ValueError("Berkas pengujian harus berada di dalam direktori manifest.")
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest in file_splits and file_splits[digest] != row["split"]:
            raise ValueError("Berkas identik tidak boleh melintasi split meskipun group_id berbeda.")
        file_splits[digest] = row["split"]
        prepared = reader.read(data, inspect_document(data, settings))
        score = detector.analyze(prepared)["score"]
        scored.append({"split": row["split"], "ai_generated": row["ai_generated"], "score": score})
    calibration = [r for r in scored if r["split"] == "calibration"]
    test = [r for r in scored if r["split"] == "test"]
    threshold = choose_threshold(calibration, args.max_false_positive_rate)
    report = {"detector": detector.public(), "suggested_threshold": threshold,
              "max_false_positive_rate": args.max_false_positive_rate,
              "calibration": metrics(calibration, threshold), "test": metrics(test, threshold),
              "configuration_changed": False,
              "note": "Hasil berlaku untuk sampel berlabel ini; jumlah sampel dan keterwakilan harus dinilai sebelum digunakan."}
    if args.output:
        write_private(args.output, report)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
