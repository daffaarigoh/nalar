"""Live doctor evidence check using public names and synthetic controls only."""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from medika.config import Settings
from medika.directory import WebSearchAdapter, _atomic_write_json

CASES = (
    {"id": "public_brimob", "doctor": "drg. Margareth Dearesty", "facility": "Rumah Sakit Bhayangkara Brimob Kelapa Dua Depok", "city": "Depok", "control": "public_affiliation"},
    {"id": "brimob_short_name", "doctor": "drg. Margareth Dearesty", "facility": "RS Bhayangkara Brimob", "city": "Depok", "control": "public_affiliation"},
    {"id": "brimob_wrong_city", "doctor": "drg. Margareth Dearesty", "facility": "RS Bhayangkara Brimob", "city": "Bandung", "control": "must_not_confirm_other_city"},
    {"id": "brimob_missing_doctor", "doctor": "drg. Rekaan Qxz731 Tidakada", "facility": "RS Bhayangkara Brimob", "city": "Depok", "control": "synthetic_must_not_confirm"},
    {"id": "public_siloam", "doctor": "dr. Vito Anggarino Damay", "facility": "Siloam Hospitals Lippo Village", "city": "Tangerang", "control": "public_affiliation"},
    {"id": "public_rscm", "doctor": "dr. Ari Fahrial Syam", "facility": "RSCM", "city": "Jakarta Pusat", "control": "public_affiliation"},
    {"id": "wrong_branch", "doctor": "dr. Vito Anggarino Damay", "facility": "Siloam Hospitals Bogor", "city": "Bogor", "control": "must_not_confirm_other_branch"},
    {"id": "wrong_city", "doctor": "dr. Ari Fahrial Syam", "facility": "RSCM", "city": "Medan", "control": "must_not_confirm_other_city"},
    {"id": "synthetic_doctor", "doctor": "dr. Rekaan Qxz731 Tidakada", "facility": "RSCM", "city": "Jakarta Pusat", "control": "synthetic_must_not_confirm"},
    {"id": "limited_public_presence", "doctor": "dr. Adityana Sulistyo", "facility": "Klinik Pratama Guci Medika", "city": "Bekasi", "control": "exploratory_no_assumed_affiliation"},
)


def probe(output: Path, case_ids=None):
    settings = Settings.load()
    adapter = WebSearchAdapter(settings.web_search_base_url, timeout=settings.web_search_timeout,
        count=settings.web_search_count, lang=settings.web_search_lang, official_sources=settings.doctor_official_sources)
    report = {"checked_at": datetime.now(timezone.utc).isoformat(), "cases": [],
        "limitations": ["Public search evidence does not prove attendance on the letter date, active STR/SIP, or authorship.",
                        "No result is not proof of absence; these controls do not estimate population accuracy."]}
    try:
        for case in CASES:
            if case_ids and case["id"] not in case_ids:
                continue
            started = time.monotonic()
            result, note = adapter.lookup_doctor(case["doctor"], case["facility"], case["city"])
            row = {**case, **result, "service_note": note, "elapsed_ms": round((time.monotonic()-started)*1000)}
            report["cases"].append(row)
            _atomic_write_json(output, report)
            print(json.dumps({"case": case["id"], "status": result["status"], "source_url": (result.get("matched_record") or {}).get("source_url"), "elapsed_ms": row["elapsed_ms"]}), flush=True)
        report["complete"] = True
        _atomic_write_json(output, report)
        return report
    finally:
        adapter.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-json", type=Path, required=True)
    parser.add_argument("--case", action="append", choices=[case["id"] for case in CASES])
    args = parser.parse_args()
    probe(args.output_json, args.case)
