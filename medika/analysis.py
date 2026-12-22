from __future__ import annotations

import re
import math
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .provider import PROMPT_VERSION, ProviderError
from .evidence import MONTHS, ground_extraction, supported
from .directory import facility_similarity
from .locations import issuance_relationship
from .explanations import explain
from .facilities import facility_assessment
from .doctors import doctor_assessment
from .reading import ReadingNote, reading_assessment, reading_label

POLICY_VERSION = "medika-decision-v17"
PASS_THRESHOLD = 80
MAX_SCORE = 100
MAX_REST_DAYS = 7
EXTENDED_REST_DAYS = 14
MAX_ISSUE_DATE_DIFF_DAYS = 3
EXTENDED_ISSUE_DATE_DIFF_DAYS = 7

_MONTH_ALT = "|".join(sorted(MONTHS, key=len, reverse=True))
_DATE_TEXT_RE = re.compile(
    rf"\b(\d{{1,2}})\s+({_MONTH_ALT})\.?\s+(\d{{4}})\b",
    re.IGNORECASE,
)
_DATE_MDY_TEXT_RE = re.compile(
    rf"\b({_MONTH_ALT})\.?\s+(\d{{1,2}}),?\s*(\d{{4}})\b",
    re.IGNORECASE,
)
_DATE_NUM_RE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b")
_STOPWORDS = frozenset({
    "rs", "rsu", "rsud", "rsia", "rumah", "sakit", "klinik", "puskesmas",
    "pratama", "utama", "kota", "kab", "kabupaten", "prov", "provinsi",
    "dr", "dokter", "jl", "jalan", "no", "nomor", "kec", "kecamatan",
    "kel", "kelurahan",
})


class Extracted(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)
    document_type: Literal["sick_letter", "health_letter", "visit_letter", "prescription", "referral", "receipt", "blank_form", "other", "unknown"]
    transcribed_text: str = Field(default="", max_length=8000)
    patient_name: str | None = Field(default=None, max_length=200)
    doctor_name: str | None = Field(default=None, max_length=200)
    facility_name: str | None = Field(default=None, max_length=200)
    facility_address: str | None = Field(default=None, max_length=300)
    facility_city: str | None = Field(default=None, max_length=120)
    issue_city: str | None = Field(default=None, max_length=120)
    stamp_text: str | None = Field(default=None, max_length=200)
    letter_number: str | None = Field(default=None, max_length=120)
    sip_number: str | None = Field(default=None, max_length=120)
    raw_issue_date: str | None = Field(default=None, max_length=120)
    raw_rest_start: str | None = Field(default=None, max_length=120)
    raw_rest_end: str | None = Field(default=None, max_length=120)
    raw_rest_days: str | None = Field(default=None, max_length=120)
    issue_date: str | None = Field(default=None, max_length=40)
    rest_start: str | None = Field(default=None, max_length=40)
    rest_end: str | None = Field(default=None, max_length=40)
    rest_days: int | None = Field(default=None, ge=0, le=3650)
    sick_statement: str | None = Field(default=None, max_length=500)
    has_signature: bool | None = None
    has_qr_code: bool | None = None
    has_stamp: bool | None = None
    image_quality: Literal["clear", "blurry", "dark_or_glare", "cropped", "unknown"] = "unknown"
    cropped_critical_area: bool = False
    uncertainties: list[str] = Field(default_factory=list, max_length=12)
    reading_notes: list[ReadingNote] = Field(default_factory=list, max_length=12)
    summary: str = Field(max_length=1000)


def tokens_overlap(a: str, b: str) -> bool:
    """Compare two facility/city strings using meaningful alphanumeric tokens."""
    tokens_a = [t for t in re.findall(r"[a-z0-9]+", a.casefold()) if t not in _STOPWORDS]
    tokens_b = [t for t in re.findall(r"[a-z0-9]+", b.casefold()) if t not in _STOPWORDS]
    if not tokens_a or not tokens_b:
        ca = re.sub(r"[^a-z0-9]+", "", a.casefold())
        cb = re.sub(r"[^a-z0-9]+", "", b.casefold())
        return bool(ca and cb and (ca in cb or cb in ca))
    meaningful_a = {t for t in tokens_a if len(t) >= 3}
    meaningful_b = {t for t in tokens_b if len(t) >= 3}
    if meaningful_a & meaningful_b:
        return True
    joined_a = "".join(tokens_a)
    joined_b = "".join(tokens_b)
    return bool(joined_a and joined_b and (joined_a in joined_b or joined_b in joined_a))


def find_impossible_calendar_dates(texts: list[str | None]) -> list[str]:
    """Detect non-existent calendar dates (e.g. 31 Februari 2026) in raw text."""
    found: list[str] = []
    for raw in texts:
        if not raw:
            continue
        for match in _DATE_TEXT_RE.finditer(raw):
            day, month_name, year = int(match.group(1)), match.group(2).casefold(), int(match.group(3))
            month = MONTHS[month_name]
            try:
                date(year, month, day)
            except ValueError:
                found.append(match.group(0))
        for match in _DATE_MDY_TEXT_RE.finditer(raw):
            month_name, day, year = match.group(1).casefold(), int(match.group(2)), int(match.group(3))
            month = MONTHS[month_name]
            try:
                date(year, month, day)
            except ValueError:
                found.append(match.group(0))
        for match in _DATE_NUM_RE.finditer(raw):
            day, month, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
            try:
                date(year, month, day)
            except ValueError:
                found.append(match.group(0))
    return list(dict.fromkeys(found))


def build_blank_decision(signals: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a deterministic failed decision for blank documents without calling the LLM."""
    checks = [{
        "code": "image_readable",
        "label": "Kualitas & keterbacaan gambar",
        "kind": "hard_gate",
        "passed": False,
        "status": "fail",
        "points": None,
        "max_points": None,
        "hard_fail": True,
        "detail": "Gambar atau halaman dokumen tampak kosong atau tidak memuat tinta tulisan yang cukup.",
    }]
    return {
        "passed": False,
        "status": "fail",
        "score": 0,
        "max_score": MAX_SCORE,
        "threshold": PASS_THRESHOLD,
        "hard_gates_passed": False,
        "failed_hard_gates": ["image_readable"],
        "passed_count": 0,
        "total_checks": 1,
        "failed_checks": ["image_readable"],
        "partial_checks": [],
        "fields": {},
        "checks": checks,
        "reasons": [f"{checks[0]['label']}: {checks[0]['detail']}"],
        "explanation": explain(checks, {}, {}, signals or {}),
        "evidence": {},
        "score_meaning": "Kesesuaian administratif terhadap kebijakan; bukan probabilitas keaslian.",
        "authenticity": "not_verified",
        "tampering": "not_assessed",
        "policy_version": POLICY_VERSION,
        "prompt_version": PROMPT_VERSION,
        "signals": signals or {},
        "verification_signals": {
            "qr_decode": (signals or {}).get("qr_decode") or {"detected": False, "payloads": [], "decoded_text": None, "domain": None},
            "directory_lookup": (signals or {}).get("directory_lookup") or {
                "facility_status": "unverified",
                "matched_record": None,
                "qr_matches_issuer": False,
                "doctor_status": "unverified",
                "doctor_lookup_status": "unverified",
                "doctor_matched_record": None,
            },
        },
    }


def build_unreadable_decision(signals: dict[str, Any]) -> dict[str, Any]:
    decision = build_blank_decision(signals)
    detail = "; ".join((signals.get("quality") or {}).get("reasons") or ["Kualitas gambar tidak memenuhi keterbacaan teks penting."])
    decision["checks"][0]["detail"] = detail
    decision["reasons"] = ["Kualitas & keterbacaan gambar: " + detail]
    decision["explanation"][0]["detail"] = detail
    decision["quality_signals"] = signals.get("quality")
    return decision


def decide(raw: dict, signals: dict[str, Any] | None = None) -> dict:
    try:
        validated = Extracted.model_validate(raw)
        clean, evidence, date_issues = ground_extraction(validated.model_dump())
        fields = Extracted.model_validate(clean)
    except ValidationError:
        raise ProviderError("Informasi dari model tidak sesuai kontrak pemeriksaan. Hasil belum dapat dinilai.") from None

    sig = signals or {}
    reading = reading_assessment(fields.model_dump(), evidence)
    for note in reading["supporting"]:
        if note["field"] == "doctor_name":
            fields.doctor_name = None
        elif note["field"] == "facility_name":
            fields.facility_name = None
    date_issues = list(dict.fromkeys(date_issues + (sig.get("evidence_issues") or [])))
    text = fields.transcribed_text or ""
    checks: list[dict[str, Any]] = []

    def add_gate(code: str, label: str, ok: bool, detail: str) -> None:
        checks.append({
            "code": code,
            "label": label,
            "kind": "hard_gate",
            "passed": bool(ok),
            "status": "pass" if ok else "fail",
            "points": None,
            "max_points": None,
            "hard_fail": not bool(ok),
            "detail": detail,
        })

    def add_weighted(
        code: str,
        label: str,
        points: int,
        max_points: int,
        status: Literal["pass", "partial", "fail"],
        detail: str,
        *,
        hard_fail: bool = False,
    ) -> None:
        checks.append({
            "code": code,
            "label": label,
            "kind": "weighted",
            "passed": status == "pass",
            "status": status,
            "points": points,
            "max_points": max_points,
            "hard_fail": hard_fail,
            "detail": detail,
        })

    # === HARD GATES ===
    # 1. Image quality & readability
    if sig.get("is_blank"):
        add_gate("image_readable", "Kualitas & keterbacaan gambar", False, "Dokumen tampak kosong.")
    elif (sig.get("quality") or {}).get("readable") is False:
        add_gate("image_readable", "Kualitas & keterbacaan gambar", False,
                 "; ".join(sig["quality"].get("reasons") or ["Teks pada gambar tidak cukup tajam."]))
    elif fields.image_quality != "clear":
        quality_msg = {
            "blurry": "Gambar terlalu buram untuk memastikan seluruh isi surat.",
            "dark_or_glare": "Gambar terlalu gelap atau tertutup pantulan cahaya.",
            "cropped": "Sebagian area dokumen tampak terpotong.",
        }.get(fields.image_quality, "Kualitas gambar belum cukup jelas.")
        add_gate("image_readable", "Kualitas & keterbacaan gambar", False, quality_msg)
    elif fields.cropped_critical_area:
        add_gate("image_readable", "Kualitas & keterbacaan gambar", False, "Area penting (tanggal atau blok pengesahan) terpotong.")
    elif len(text.strip()) < 25:
        add_gate("image_readable", "Kualitas & keterbacaan gambar", False, "Teks yang terbaca pada gambar terlalu sedikit.")
    else:
        add_gate("image_readable", "Kualitas & keterbacaan gambar", True, "Gambar jelas, utuh, dan teks utama terbaca.")

    # 2. Document type
    if fields.document_type == "sick_letter":
        add_gate("document_type", "Jenis dokumen", True, "Dokumen dikenali sebagai surat keterangan sakit.")
    elif fields.document_type == "unknown":
        add_gate("document_type", "Jenis dokumen", False, "Jenis dokumen belum dapat dikenali dengan jelas.")
    else:
        add_gate("document_type", "Jenis dokumen", False, "Dokumen dikenali sebagai jenis lain, bukan surat keterangan sakit.")

    # 3. Patient identity supported by transcribed text
    if fields.patient_name:
        if text.strip() and supported(fields.patient_name, text):
            add_gate("patient_name", "Identitas pasien", True, f"Nama pasien terbaca: {fields.patient_name}.")
        else:
            fields.patient_name = None
            add_gate("patient_name", "Identitas pasien", False, "Nama pasien hasil ekstraksi tidak cocok dengan teks yang terbaca.")
    else:
        add_gate("patient_name", "Identitas pasien", False, "Nama pasien belum tersedia atau belum terbaca jelas.")

    # 4. Issuer identity (doctor or facility) — already grounded by ground_extraction()
    if fields.doctor_name or fields.facility_name:
        issuer = " · ".join(v for v in (fields.doctor_name, fields.facility_name) if v)
        add_gate("issuer_present", "Keberadaan penerbit", True, f"Penerbit terbaca: {issuer}.")
    else:
        add_gate("issuer_present", "Keberadaan penerbit", False, "Nama dokter maupun fasilitas kesehatan belum terbaca jelas.")

    # 5. Sick statement supported by transcribed text
    if fields.sick_statement and text.strip() and supported(fields.sick_statement, text):
        add_gate("sick_statement", "Keterangan sakit / istirahat", True, fields.sick_statement)
    else:
        add_gate("sick_statement", "Keterangan sakit / istirahat", False, "Pernyataan sakit atau kebutuhan istirahat belum terbaca atau tidak cocok teks.")

    # 6. Dates completeness & calendar validity (catching impossible raw dates)
    parsed_dates: dict[str, date] = {}
    invalid_iso_dates = False
    for key in ("issue_date", "rest_start", "rest_end"):
        val = getattr(fields, key)
        if val:
            try:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", val):
                    raise ValueError()
                parsed_dates[key] = date.fromisoformat(val)
            except ValueError:
                invalid_iso_dates = True
                setattr(fields, key, None)

    impossible_dates = find_impossible_calendar_dates([
        fields.raw_issue_date,
        fields.raw_rest_start,
        fields.raw_rest_end,
        text,
    ])
    issue_dt = parsed_dates.get("issue_date")
    start_dt = parsed_dates.get("rest_start")
    end_dt = parsed_dates.get("rest_end")

    if date_issues:
        add_gate("dates_valid", "Kelengkapan & keabsahan tanggal", False, " ".join(date_issues))
    elif impossible_dates:
        add_gate("dates_valid", "Kelengkapan & keabsahan tanggal", False, f"Ditemukan tanggal kalender tidak valid: {', '.join(impossible_dates)}.")
    elif invalid_iso_dates:
        add_gate("dates_valid", "Kelengkapan & keabsahan tanggal", False, "Terdapat tanggal yang tidak dapat diinterpretasikan secara pasti.")
    elif not (issue_dt and start_dt and end_dt and fields.rest_days is not None):
        missing = []
        if not start_dt:
            missing.append("tanggal mulai")
        if not end_dt:
            missing.append("tanggal selesai")
        if fields.rest_days is None:
            missing.append("durasi hari")
        if not issue_dt:
            missing.append("tanggal terbit")
        add_gate("dates_valid", "Kelengkapan & keabsahan tanggal", False, f"Data tanggal belum lengkap atau belum pasti ({', '.join(missing)}).")
    elif fields.rest_days < 1:
        add_gate("dates_valid", "Kelengkapan & keabsahan tanggal", False, f"Durasi istirahat {fields.rest_days} hari tidak valid (minimal 1 hari).")
    else:
        derived = [key for key in ("rest_end", "rest_days") if evidence.get(key, {}).get("source") == "calculated"]
        note = " Tanggal selesai/durasi dilengkapi melalui perhitungan server dari kutipan yang tersedia." if derived else ""
        contextual = [f"{evidence[key]['quote']} → {getattr(fields, key)}" for key in ("issue_date", "rest_start", "rest_end")
                      if evidence.get(key, {}).get("source") == "contextual"]
        context_note = " Tanggal singkat dilengkapi dari konteks tahun pada surat: " + "; ".join(contextual) + "." if contextual else ""
        add_gate("dates_valid", "Kelengkapan & keabsahan tanggal", True, "Tanggal dan durasi istirahat dapat ditentukan." + note + context_note)

    # 7. Inclusive date consistency
    if date_issues:
        add_gate("date_consistency", "Konsistensi periode istirahat", False, "Ekstraksi tanggal/durasi bertentangan dengan bukti: " + " ".join(date_issues))
    elif start_dt and end_dt and fields.rest_days is not None:
        days = (end_dt - start_dt).days + 1
        if days < 1:
            add_gate("date_consistency", "Konsistensi periode istirahat", False, "Tanggal akhir istirahat mendahului tanggal mulai.")
        elif days != fields.rest_days:
            add_gate("date_consistency", "Konsistensi periode istirahat", False, f"Rentang tanggal berjumlah {days} hari, berbeda dari durasi {fields.rest_days} hari (hitungan inklusif).")
        else:
            add_gate("date_consistency", "Konsistensi periode istirahat", True, f"Rentang tanggal dan durasi konsisten ({days} hari inklusif).")
    else:
        add_gate("date_consistency", "Konsistensi periode istirahat", False, "Tanggal mulai, selesai, atau durasi belum lengkap untuk pencocokan konsistensi.")

    # === WEIGHTED CRITERIA (Total 100 points) ===
    qr_decode = sig.get("qr_decode") if isinstance(sig.get("qr_decode"), dict) else {}
    directory_lookup = sig.get("directory_lookup") if isinstance(sig.get("directory_lookup"), dict) else {}
    if not fields.facility_name:
        directory_lookup = {
            "facility_status": "unverified",
            "matched_record": None,
            "qr_matches_issuer": False,
            "doctor_status": "unverified",
            "doctor_lookup_status": "unverified",
            "doctor_matched_record": None,
        }
    facility_status = directory_lookup.get("facility_status") or "unverified"
    matched_record = directory_lookup.get("matched_record") if isinstance(directory_lookup.get("matched_record"), dict) else None
    qr_matched_issuer = bool(directory_lookup.get("qr_matches_issuer"))

    # 1. Authorization (35 points): wet signature or QR + stamp
    has_sig = fields.has_signature is True
    # A decoded QR anywhere in a file (e.g. payment QR in an attachment) must not
    # become an authorization mark on the primary letter.
    local_qr = sig.get("qr_readable") if isinstance(sig.get("qr_readable"), dict) else {}
    has_qr = fields.has_qr_code is True and local_qr.get("detected") is True
    has_doctor_auth = has_sig or has_qr
    has_stamp = fields.has_stamp is True

    qr_note = ""
    if qr_decode.get("detected"):
        if qr_decode.get("domain"):
            qr_note = f" terdekode ({qr_decode['domain']})"
        else:
            qr_note = " terdekode lokal"
        if qr_matched_issuer:
            qr_note += " & cocok penerbit"

    if has_doctor_auth and has_stamp:
        auth_parts = []
        if has_sig:
            auth_parts.append("tanda tangan dokter")
        if has_qr:
            auth_parts.append(f"QR{qr_note}")
        auth_parts.append("stempel fasilitas")
        add_weighted(
            "authorization",
            "Bukti pengesahan (TTD/QR & stempel)",
            35,
            35,
            "pass",
            f"Pengesahan terbaca: {', '.join(auth_parts)}.",
        )
    elif has_doctor_auth and not has_stamp:
        via = (
            f"tanda tangan dan QR{qr_note}"
            if (has_sig and has_qr)
            else ("tanda tangan dokter" if has_sig else f"QR dokter{qr_note}")
        )
        add_weighted(
            "authorization",
            "Bukti pengesahan (TTD/QR & stempel)",
            26,
            35,
            "partial",
            f"Terdapat {via}, tetapi stempel fasilitas tidak ditemukan.",
        )
    elif (not has_doctor_auth) and has_stamp:
        add_weighted(
            "authorization",
            "Bukti pengesahan (TTD/QR & stempel)",
            18,
            35,
            "fail",
            ("Stempel fasilitas terbaca dan model melihat QR pada surat utama, tetapi isi QR belum berhasil didekode lokal; tanda tangan dokter juga belum terbaca. Ini kendala keterbacaan bukti pengesahan, bukan bukti surat palsu. Unggah foto lebih dekat dan fokus atau berkas asli."
             if fields.has_qr_code else
             "Stempel fasilitas terbaca, tetapi tanda tangan atau QR pengesahan dokter belum ditemukan pada surat utama."),
            hard_fail=True,
        )
    else:
        add_weighted(
            "authorization",
            "Bukti pengesahan (TTD/QR & stempel)",
            0,
            35,
            "fail",
            "Tidak ditemukan tanda tangan, QR dokter, maupun stempel fasilitas.",
            hard_fail=True,
        )

    # 2. Issuer completeness (13 points)
    if fields.facility_name and fields.doctor_name:
        add_weighted(
            "issuer_completeness",
            "Kelengkapan penerbit (RS & dokter)",
            13,
            13,
            "pass",
            f"Fasilitas ({fields.facility_name}) dan dokter ({fields.doctor_name}) sama-sama terbaca.",
        )
    elif fields.facility_name or fields.doctor_name:
        found_label = fields.facility_name or fields.doctor_name
        missing_label = "nama dokter" if fields.facility_name else "nama fasilitas kesehatan"
        add_weighted(
            "issuer_completeness",
            "Kelengkapan penerbit (RS & dokter)",
            7,
            13,
            "partial",
            f"Hanya {found_label} yang terbaca; {missing_label} tidak tersedia.",
        )
    else:
        add_weighted(
            "issuer_completeness",
            "Kelengkapan penerbit (RS & dokter)",
            0,
            13,
            "fail",
            "Nama fasilitas kesehatan maupun dokter belum terbaca.",
        )

    # 3. Internal issuer consistency (4 points); external search has its own criterion.
    checked_pairs: list[str] = []
    mismatched_pairs: list[str] = []
    supporting_notes: list[str] = []
    # A fabricated, unsupported stamp quote is not evidence of a contradiction.
    if fields.facility_name and fields.stamp_text:
        if facility_similarity(fields.facility_name, fields.stamp_text) >= .9:
            checked_pairs.append("nama fasilitas pada kop cocok dengan stempel")
        elif tokens_overlap(fields.facility_name, fields.stamp_text):
            supporting_notes.append("Nama pada kop dan stempel mempunyai unsur nama bersama, tetapi hubungan nama resmi/cabang belum terbukti")
        else:
            mismatched_pairs.append(f"kop ({fields.facility_name}) berbeda dengan teks stempel ({fields.stamp_text})")

    header_loc = fields.facility_city or fields.facility_address
    reference_province = (matched_record or {}).get("province", "") if facility_status in {"matched", "matched_live", "matched_region"} else ""
    relation = issuance_relationship(fields.issue_city, fields.facility_city, fields.facility_address or "",
                                     reference_province=reference_province)
    sig = {**sig, "issuer_location": relation}
    if fields.issue_city and header_loc:
        location_note = f"tempat penandatanganan ({fields.issue_city}), lokasi kop ({header_loc}): {relation['detail']}"
        if relation["relation"] in {"same", "broader_region"}:
            checked_pairs.append(location_note)
        elif relation["blocking"]:
            mismatched_pairs.append(location_note)
        else:
            supporting_notes.append(location_note)

    if qr_matched_issuer:
        checked_pairs.append("payload QR selaras dengan penerbit")

    if mismatched_pairs:
        add_weighted("issuer_consistency", "Konsistensi penerbit dalam surat", 0, 4, "fail",
                     f"Ditemukan ketidaksesuaian penerbit: {'; '.join(mismatched_pairs)}.", hard_fail=True)
    elif supporting_notes:
        add_weighted("issuer_consistency", "Konsistensi penerbit dalam surat", 2, 4, "partial",
                     "Catatan hubungan penerbit: " + "; ".join(supporting_notes) + ".")
    elif checked_pairs:
        add_weighted("issuer_consistency", "Konsistensi penerbit dalam surat", 4, 4, "pass",
                     f"Konsisten: {'; '.join(checked_pairs)}.")
    else:
        add_weighted("issuer_consistency", "Konsistensi penerbit dalam surat", 0, 4, "partial",
                     "Teks stempel atau pasangan lokasi pada surat belum cukup untuk diperiksa kesesuaiannya.")

    facility = facility_assessment(directory_lookup, fields.facility_name)
    add_weighted("facility_lookup", "Pencarian fasilitas di Google", facility["points"], 4,
                 facility["status"], facility["detail"])
    checks[-1].update({key: facility[key] for key in ("assessment", "lookup_status", "lookup_provider")})

    doctor = doctor_assessment(directory_lookup, fields.doctor_name, fields.facility_name)
    exclude_doctor = doctor["confidence"] is None and doctor["lookup_status"] in {
        "lookup_error", "quota_exceeded", "identity_uncertain", "not_found"}
    add_weighted("doctor_lookup", "Kekuatan bukti dokter", doctor["points"], 4,
                 doctor["status"], doctor["detail"])
    checks[-1].update({key: doctor[key] for key in ("assessment", "lookup_status", "lookup_provider", "confidence")})
    checks[-1]["excluded"] = exclude_doctor
    if exclude_doctor:
        checks[-1].update(points=None, max_points=0)
    directory_lookup = {**directory_lookup, "doctor_confidence": doctor["confidence"]}
    sig = {**sig, "directory_lookup": directory_lookup}

    # 4. Supporting administrative details (5 points)
    support_items = []
    if fields.letter_number:
        support_items.append("nomor surat")
    if fields.sip_number:
        support_items.append("SIP/STR dokter")
    if fields.facility_address or fields.facility_city:
        support_items.append("alamat/kota fasilitas")
    # Directory consistency already contributes to issuer_consistency.
    # Do not count that same observation a second time as administrative evidence.
    if len(support_items) >= 2:
        add_weighted(
            "issuer_supporting_details",
            "Atribut administratif penerbit",
            5,
            5,
            "pass",
            f"Memuat {', '.join(support_items)}.",
        )
    elif len(support_items) == 1:
        add_weighted(
            "issuer_supporting_details",
            "Atribut administratif penerbit",
            3,
            5,
            "partial",
            f"Memuat {support_items[0]} (atribut pendukung lainnya tidak tercantum).",
        )
    else:
        add_weighted(
            "issuer_supporting_details",
            "Atribut administratif penerbit",
            0,
            5,
            "partial",
            "Nomor surat, SIP/STR, alamat fasilitas, maupun kecocokan referensi tidak terbaca.",
        )

    # 5. Reasonable rest duration (10 points; >14 days or <1 day is hard fail)
    if fields.rest_days is None or fields.rest_days < 1:
        add_weighted(
            "duration_reasonable",
            f"Kewajaran durasi (1–{MAX_REST_DAYS} hari)",
            0,
            10,
            "fail",
            "Durasi istirahat belum terbaca atau kurang dari 1 hari.",
            hard_fail=True,
        )
    elif fields.rest_days <= MAX_REST_DAYS:
        add_weighted(
            "duration_reasonable",
            f"Kewajaran durasi (1–{MAX_REST_DAYS} hari)",
            10,
            10,
            "pass",
            f"Durasi istirahat {fields.rest_days} hari berada dalam batas wajar.",
        )
    elif fields.rest_days <= EXTENDED_REST_DAYS:
        add_weighted(
            "duration_reasonable",
            f"Kewajaran durasi (1–{MAX_REST_DAYS} hari)",
            5,
            10,
            "partial",
            f"Durasi istirahat {fields.rest_days} hari melampaui batas standar {MAX_REST_DAYS} hari (maksimal toleransi {EXTENDED_REST_DAYS} hari).",
        )
    else:
        add_weighted(
            "duration_reasonable",
            f"Kewajaran durasi (1–{MAX_REST_DAYS} hari)",
            0,
            10,
            "fail",
            f"Durasi istirahat {fields.rest_days} hari melebihi batas maksimal {EXTENDED_REST_DAYS} hari.",
            hard_fail=True,
        )

    # 6. Reasonable issue date vs rest start (10 points; >7 days is hard fail)
    if issue_dt and start_dt:
        diff_days = abs((issue_dt - start_dt).days)
        if diff_days <= MAX_ISSUE_DATE_DIFF_DAYS:
            add_weighted(
                "issue_date_reasonable",
                f"Kewajaran tanggal terbit (±{MAX_ISSUE_DATE_DIFF_DAYS} hari)",
                10,
                10,
                "pass",
                f"Tanggal terbit selisih {diff_days} hari dari tanggal mulai istirahat.",
            )
        elif diff_days <= EXTENDED_ISSUE_DATE_DIFF_DAYS:
            add_weighted(
                "issue_date_reasonable",
                f"Kewajaran tanggal terbit (±{MAX_ISSUE_DATE_DIFF_DAYS} hari)",
                5,
                10,
                "partial",
                f"Tanggal surat terpaut {diff_days} hari dari mulai istirahat (toleransi lanjut ±{EXTENDED_ISSUE_DATE_DIFF_DAYS} hari).",
            )
        else:
            add_weighted(
                "issue_date_reasonable",
                f"Kewajaran tanggal terbit (±{MAX_ISSUE_DATE_DIFF_DAYS} hari)",
                0,
                10,
                "fail",
                f"Tanggal surat terpaut {diff_days} hari dari mulai istirahat (melebihi batas ±{EXTENDED_ISSUE_DATE_DIFF_DAYS} hari).",
                hard_fail=True,
            )
    else:
        add_weighted(
            "issue_date_reasonable",
            f"Kewajaran tanggal terbit (±{MAX_ISSUE_DATE_DIFF_DAYS} hari)",
            0,
            10,
            "fail",
            "Tanggal terbit atau tanggal mulai istirahat belum tersedia untuk dicek.",
            hard_fail=True,
        )

    # Reading uncertainty belongs to the affected field, never to a count of notes.
    if reading["blocking"]:
        affected = ", ".join(dict.fromkeys(reading_label(n["field"]) for n in reading["blocking"]))
        reading_detail = f"Pembacaan {affected} masih ambigu; lihat parameter terkait untuk bagian yang perlu diperjelas."
    elif reading["supporting"]:
        reading_detail = "Informasi utama dapat digunakan. Catatan pendukung: " + "; ".join(dict.fromkeys(n["detail"] for n in reading["supporting"])) + "."
    else:
        reading_detail = "Identitas, keterangan sakit, dan periode istirahat dapat dibaca dengan konteks surat."
    add_weighted("no_uncertainties", "Kejelasan informasi utama", 0 if reading["blocking"] else 15, 15,
                 "partial" if reading["blocking"] else "pass", reading_detail)
    targets = {"patient_name": "patient_name", "doctor_name": "issuer_present", "facility_name": "issuer_present",
               "issue_date": "dates_valid", "rest_start": "dates_valid", "rest_end": "dates_valid",
               "rest_days": "duration_reasonable", "sick_statement": "sick_statement", "authorization": "authorization"}
    for note in reading["blocking"]:
        check = next((c for c in checks if c["code"] == targets.get(note["field"])), None)
        if check:
            check.update(passed=False, status="fail", hard_fail=True)
            if check["kind"] == "weighted":
                check["points"] = 0
            check["detail"] = f"{reading_label(note['field']).capitalize()} belum dapat dipastikan: {note['detail']}."

    if sig.get("document_conflicts"):
        add_gate("document_consistency", "Kesatuan dokumen dan pasien", False, " ".join(sig["document_conflicts"]))
    ocr = sig.get("independent_ocr")
    if isinstance(ocr, dict) and ocr.get("enabled"):
        if ocr.get("status") != "completed" or not isinstance(ocr.get("fields"), dict):
            raise ProviderError("Pemeriksaan OCR lokal belum berhasil; tidak ada keputusan surat.")
        failed_fields = [key for key, value in ocr["fields"].items() if value.get("status") in {"conflicting", "unreadable"}]
        unsupported = [key for key, value in ocr["fields"].items() if value.get("status") == "unsupported"]
        labels = {"patient_name": "nama pasien", "issue_date": "tanggal terbit", "rest_start": "tanggal mulai", "rest_end": "tanggal selesai"}
        add_gate("independent_ocr", "Bukti pembacaan OCR lokal", not failed_fields,
                 ("Bacaan utama tidak bertentangan dengan OCR lokal. "
                  + ("Sebagian tulisan tidak memperoleh bacaan OCR tambahan." if unsupported else "Nama dan tanggal memperoleh dukungan pembacaan.")) if not failed_fields else
                 "Bukti pembacaan independen tidak memenuhi pada " + ", ".join(labels.get(key, key) for key in failed_fields)
                 + ". Perjelas bagian tersebut agar bacaannya dapat dicocokkan.")
    ai = sig.get("ai_detection")
    if isinstance(ai, dict) and ai.get("enabled"):
        if (ai.get("status") != "completed" or type(ai.get("score")) not in {int, float}
                or not math.isfinite(ai["score"]) or not 0 <= ai["score"] <= 1
                or type(ai.get("threshold")) not in {int, float}
                or not math.isfinite(ai["threshold"]) or not 0 < ai["threshold"] <= 1):
            raise ProviderError("Pemeriksaan AI belum berhasil diproses; tidak ada keputusan surat.")
        provenance = ai.get("ai_provenance") if isinstance(ai.get("ai_provenance"), dict) else {}
        provenance_detected = bool(provenance.get("detected"))
        provenance_signals = provenance.get("signals") if isinstance(provenance.get("signals"), list) else []
        ai_ok = ai["score"] < ai["threshold"] and not provenance_detected
        provenance_note = (f" Metadata generator terdeteksi: {', '.join(map(str, provenance_signals))}."
                           if provenance_detected else "")
        add_gate("ai_detection", "Integritas AI", ai_ok,
                 f"Skor {ai['score']:.4f} {'di bawah' if ai['score'] < ai['threshold'] else 'mencapai atau melewati'} ambang {ai['threshold']:.4f}."
                 + (" Memenuhi pemeriksaan integritas AI." if ai_ok else " Belum memenuhi pemeriksaan integritas AI.")
                 + provenance_note)


    score = sum(c["points"] for c in checks if c["kind"] == "weighted" and c["points"] is not None)
    if exclude_doctor:
        score = round(score * MAX_SCORE / (MAX_SCORE - 4), 2)
    failed_hard_gates = [c["code"] for c in checks if c["hard_fail"]]
    hard_gates_passed = len(failed_hard_gates) == 0
    passed = hard_gates_passed and (score >= PASS_THRESHOLD)
    status = "pass" if passed else "fail"
    failed_checks = [c["code"] for c in checks if c["status"] == "fail"]
    partial_checks = [c["code"] for c in checks if c["status"] == "partial"]
    passed_count = sum(1 for c in checks if c["status"] == "pass")

    if passed:
        if partial_checks:
            reasons = [f"Skor {score}/{MAX_SCORE} memenuhi ambang ({PASS_THRESHOLD}) dengan catatan parsial pada {len(partial_checks)} aspek."]
        else:
            reasons = [f"Seluruh syarat wajib terpenuhi dengan skor {score}/{MAX_SCORE} (ambang {PASS_THRESHOLD})."]
    else:
        reasons = [f"{c['label']}: {c['detail']}" for c in checks if c["hard_fail"]]
        if not reasons:
            reasons = [f"Skor akhir {score}/{MAX_SCORE} di bawah ambang kelulusan ({PASS_THRESHOLD})."]
            reasons.extend(f"{c['label']}: {c['detail']}" for c in checks if c["status"] in {"fail", "partial"})

    explanation = explain(checks, fields.model_dump(), evidence, sig)
    next(item for item in explanation if item["code"] == "facility_lookup")["action"] = facility["action"]
    next(item for item in explanation if item["code"] == "doctor_lookup")["action"] = doctor["action"]
    return {
        "passed": passed,
        "status": status,
        "score": score,
        "max_score": MAX_SCORE,
        "threshold": PASS_THRESHOLD,
        "hard_gates_passed": hard_gates_passed,
        "failed_hard_gates": failed_hard_gates,
        "passed_count": passed_count,
        "total_checks": len(checks),
        "failed_checks": failed_checks,
        "partial_checks": partial_checks,
        "fields": fields.model_dump(),
        "checks": checks,
        "reasons": reasons,
        "decision_summary": (f"Surat memenuhi pemeriksaan untuk istirahat {fields.rest_days} hari, "
                             f"{start_dt:%d/%m/%Y}–{end_dt:%d/%m/%Y}. "
                             + ("Tanggal singkat dipahami menggunakan konteks tahun pada surat. "
                                if any(item.get("source") == "contextual" for item in evidence.values()) else "")
                             + ("Nama dokter kurang jelas; nama fasilitas dan pengesahan tetap terbaca."
                                if any(n["field"] == "doctor_name" for n in reading["supporting"]) else "Informasi utama dan pengesahan terbaca."))
                            if passed else " ".join(reasons[:2]),
        "explanation": explanation,
        "evidence": evidence,
        "quality_signals": sig.get("quality"),
        "score_meaning": "Kesesuaian administratif terhadap kebijakan; bukan probabilitas keaslian.",
        "authenticity": "not_verified",
        "tampering": "ai_screened" if isinstance(ai, dict) and ai.get("enabled") else "not_assessed",
        "policy_version": POLICY_VERSION,
        "prompt_version": PROMPT_VERSION,
        "verification_signals": {
            "reading_assessment": reading,
            "reading_retry": sig.get("reading_retry") or {"attempted": False},
            "issuer_location": relation,
            "qr_readable": {**local_qr, "accepted_for_authorization": has_qr},
            "independent_ocr": ocr or {"enabled": False, "status": "disabled"},
            "ai_detection": ai or {"enabled": False, "status": "disabled"},
            "qr_decode": {
                "detected": bool(qr_decode.get("detected")),
                "decoded_text": qr_decode.get("decoded_text"),
                "domain": qr_decode.get("domain"),
            },
            "directory_lookup": directory_lookup or {
                "facility_status": "unverified",
                "matched_record": None,
                "qr_matches_issuer": False,
                "doctor_status": "unverified",
                "doctor_lookup_status": "unverified",
                "doctor_matched_record": None,
            },
        },
    }
