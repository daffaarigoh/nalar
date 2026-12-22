"""On-demand advisory only. Never forward fields, identifiers, text or the verdict."""
import json

from fastapi import HTTPException

from .helpdesk import parse_answer

CODES = frozenset("""
image_readable document_type patient_name issuer_present sick_statement dates_valid
date_consistency authorization issuer_completeness issuer_consistency issuer_supporting_details
facility_lookup doctor_lookup duration_reasonable issue_date_reasonable no_uncertainties
document_consistency independent_ocr ai_detection
""".split())
OPTIONS = {
    "pass": "Seluruh syarat wajib terpenuhi dan bukti administratif pendukung cukup.",
    "fail": "Ada syarat wajib yang gagal atau bukti administratif jelas tidak memadai.",
    "review": "Tidak ada kegagalan wajib, namun bukti pendukung meragukan atau kurang lengkap.",
}
QUESTION = {"decision": {"type": "choice", "criteria": OPTIONS,
            "instructions": "Nilai kelengkapan administratif. Jika ada required_failed pilih fail. "
                            "Abaikan excluded. Status partial berarti sebagian bukti tersedia."}}


def evidence(result):
    data = {}
    for check in result.get("checks", []):
        code = check.get("code")
        status = check.get("status")
        if code not in CODES or status not in ("pass", "partial", "fail") or code in data:
            raise HTTPException(409, "Parameter pemeriksaan belum didukung.")
        if check.get("hard_fail") or (check.get("kind") == "hard_gate" and status != "pass"):
            status = "required_failed"
        elif check.get("excluded"):
            status = "excluded"
        data[code] = status
    if not data or type(result.get("passed")) is not bool:
        raise HTTPException(409, "Hasil pemeriksaan belum lengkap.")
    return data


def compare(service, result):
    state = evidence(result)
    official = "pass" if result["passed"] else "fail"

    def parse(answers):
        choice = parse_answer(answers["decision"], OPTIONS)
        return dict(official=official, decision=choice["code"], confidence=choice["confidence"],
                    agreement=choice["code"] == official,
                    conflict=choice["code"] == "pass" and "required_failed" in state.values())

    return service.decide(json.dumps(state, sort_keys=True), QUESTION, parse)
