"""Compare administrative decisions using existing synthetic test fixtures only."""
import json
import runpy

from fastapi import HTTPException

from medika.analysis import decide
from medika.config import ROOT, Settings
from medika.helpdesk import Helpdesk
from medika.shadow import compare

CASES = {
    "Kontrol": {},
    "Tanpa stempel": {"has_stamp": False, "stamp_text": None},
    "Tanpa tanda tangan": {"has_signature": False},
    "Tanpa otorisasi": {"has_signature": False, "has_stamp": False, "stamp_text": None},
    "Buram": {"image_quality": "blurry"},
    "Terpotong": {"cropped_critical_area": True},
    "Nama kosong": {"patient_name": None},
    "Jenis lain": {"document_type": "other"},
    "Tanpa tanggal mulai": {"rest_start": None},
    "Durasi berbeda": {"rest_days": 8},
    "Tanggal terbalik": {"rest_end": "2026-11-18"},
    "Tanpa nomor surat": {"letter_number": None},
    "Tanpa nomor izin": {"sip_number": None},
    "Tanpa alamat": {"facility_address": None},
    "Tanpa penerbit": {"doctor_name": None, "facility_name": None},
    "Tanpa pernyataan": {"sick_statement": None},
}


def run():
    fixture = runpy.run_path(str(ROOT / "tests/test_baseline.py"))["result"]
    service = Helpdesk(Settings.load().decision_url)
    results = []
    raw = fixture()
    matched = {"directory_lookup": {
        "facility_status": "matched_live", "lookup_enabled": True,
        "matched_record": {"official_name": raw["facility_name"], "city": raw["facility_city"],
                           "source": "google_places_live"},
        "doctor_lookup_status": "matched_at_facility", "doctor_lookup_enabled": True,
        "doctor_matched_record": {"doctor_name": raw["doctor_name"], "facility_name": raw["facility_name"],
                                  "matched_title": raw["doctor_name"]+" - "+raw["facility_name"],
                                  "source_url": "https://example.org/test", "evidence_level": "official_page",
                                  "page_status": "read", "location_status": "matched", "source": "web_search_live"}}}
    cases = [(k, v, {}) for k, v in CASES.items()]
    cases += [(k+" · direktori cocok", CASES[k], matched)
              for k in ("Kontrol", "Tanpa stempel", "Tanpa tanda tangan", "Buram")]
    for title, changes, signals in cases:
        result = decide(fixture(**changes), signals)
        row = dict(title=title, score=result["score"], official=result["status"],
                   failed=result["failed_hard_gates"])
        try:
            row.update(compare(service, result))
        except HTTPException as exc:
            row["error"] = exc.status_code
        results.append(row)
        print(title, row["score"], row["official"], row.get("decision", row.get("error")), flush=True)
    return results


if __name__ == "__main__":
    results = run()
    if not all("decision" in row for row in results):
        raise SystemExit("Respons tidak lengkap; hasil tidak disimpan.")
    (ROOT / "docs/benchmarks/shadow-latest.json").write_text(json.dumps(results, indent=2)+"\n")
