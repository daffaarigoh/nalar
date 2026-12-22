"""Check Lisa → Google Places on public/synthetic names, without patient data."""
from __future__ import annotations
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from medika.config import Settings
from medika.directory import EntityDirectory, _atomic_write_json


def probe():
    settings = Settings.load()
    directory = EntityDirectory(settings)
    report = {"checked_at": datetime.now(timezone.utc).isoformat(),
              "configured_chain": directory.facility_chain(), "cases": []}
    try:
        for name, city in (("RSUPN Dr. Cipto Mangunkusumo", "Jakarta Pusat"),
                           ("RS Cakrawala Sentosa QXZ731", "Jakarta Pusat")):
            result = directory.verify({"facility_name": name, "facility_city": city})
            report["cases"].append({"facility_name": name, "city": city,
                "status": result["facility_status"], "source": result.get("lookup_provider"),
                "attempts": result.get("lookup_attempts", []), "matched_record": result.get("matched_record")})
        return report
    finally:
        directory.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-json", type=Path, required=True)
    args = parser.parse_args()
    report = probe()
    _atomic_write_json(args.output_json, report)
    print(json.dumps(report, ensure_ascii=False))
