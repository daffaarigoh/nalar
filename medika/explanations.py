"""Deterministic insights for every criterion, including passing criteria."""
from __future__ import annotations

RULES = {
    "image_readable": ("Teks penting dan area wajib harus terbaca pada gambar yang cukup jelas.", []),
    "document_type": ("Dokumen memuat keterangan sakit atau kebutuhan istirahat untuk pasien tertentu.", ["sick_statement"]),
    "patient_name": ("Identitas pasien harus didukung teks yang terbaca.", ["patient_name"]),
    "issuer_present": ("Nama dokter atau fasilitas harus didukung bacaan dokumen.", ["doctor_name", "facility_name"]),
    "sick_statement": ("Pernyataan sakit/istirahat harus mempunyai kutipan literal, dengan toleransi pemisah yang aman.", ["sick_statement"]),
    "dates_valid": ("Tanggal singkat boleh menggunakan tahun dari tanggal terkait pada surat yang sama; durasi dihitung secara inklusif.", ["issue_date", "rest_start", "rest_end", "rest_days"]),
    "date_consistency": ("Rentang inklusif: tanggal selesai − tanggal mulai + 1 harus sama dengan durasi.", ["rest_start", "rest_end", "rest_days"]),
    "authorization": ("Pengesahan memerlukan tanda tangan visual atau QR yang terbaca pada halaman surat utama; stempel memberi dukungan tambahan.", ["stamp_text"]),
    "issuer_completeness": ("Kelengkapan nama dokter dan fasilitas menyumbang skor penerbit.", ["doctor_name", "facility_name"]),
    "issuer_consistency": ("Bedakan identitas penerbit, alamat fasilitas, tempat penandatanganan, dan tingkat wilayah; kedekatan bukan bukti kesamaan fasilitas.", ["facility_name", "stamp_text", "facility_city", "facility_address", "issue_city"]),
    "facility_lookup": ("Nama dan lokasi fasilitas dicocokkan dengan layanan pencarian yang diatur server secara terpisah dari konsistensi isi surat; maksimal 4 poin pendukung.", ["facility_name", "facility_city", "facility_address"]),
    "doctor_lookup": ("Bukti dokter bernilai 0–4 poin. Persentase menunjukkan tingkat bukti publik, bukan peluang surat asli.", ["doctor_name", "facility_name"]),
    "issuer_supporting_details": ("Nomor surat, SIP/STR, dan alamat merupakan informasi administratif pendukung.", ["letter_number", "sip_number", "facility_address"]),
    "duration_reasonable": ("Durasi dibandingkan dengan kebijakan periode istirahat server.", ["rest_days"]),
    "issue_date_reasonable": ("Jarak tanggal terbit dan mulai istirahat dibandingkan dengan kebijakan server.", ["issue_date", "rest_start"]),
    "no_uncertainties": ("Catatan pembacaan dinilai per informasi; bagian pendukung yang kurang jelas tidak otomatis menggagalkan surat.", []),
    "independent_ocr": ("OCR lokal membandingkan bacaan field kritis; tidak mendapat dukungan tambahan saja bukan penggagal.", ["patient_name", "issue_date", "rest_start", "rest_end"]),
    "ai_detection": ("Integritas AI memakai skor pola gambar dan ambang server; skor bukan probabilitas keaslian atau bukti lokasi edit.", []),
    "document_consistency": ("Halaman surat utama harus konsisten untuk satu pasien; lampiran tidak melengkapi pengesahan surat utama.", ["patient_name"]),
}
ACTIONS = {
    "authorization": "Lampirkan surat dengan tanda tangan jelas atau QR pengesahan yang terbaca pada halaman surat utama.",
    "issuer_completeness": "Nama dokter dapat diperjelas untuk melengkapi informasi penerbit.",
    "image_readable": "Unggah foto fokus dan terang yang memuat seluruh bagian penting surat.",
    "dates_valid": "Lampirkan tanggal acuan dan periode istirahat yang terbaca jelas.",
    "date_consistency": "Periksa tanggal mulai, selesai, dan durasi yang tertulis pada surat.",
    "issuer_consistency": "Periksa identitas penerbit serta keterangan lokasi/cabang yang tertulis; catatan lokasi pendukung tidak otomatis menggagalkan surat.",
    "no_uncertainties": "Unggah ulang bagian informasi wajib yang belum dapat dibaca dengan pasti.",
    "ai_detection": "Lampirkan berkas asli dari penerbit. Skor tinggi perlu dibaca sesuai cakupan dan batas detektor.",
    "independent_ocr": "Unggah foto lebih jelas pada nama dan tanggal atau gunakan berkas asli.",
}


def explain(checks: list[dict], fields: dict, evidence: dict, signals: dict) -> list[dict]:
    result = []
    for check in checks:
        code = check["code"]
        rule, keys = RULES.get(code, ("Pemeriksaan berdasarkan bukti dan kebijakan server.", []))
        blocking = bool(check["hard_fail"])
        if blocking:
            impact = "Menggagalkan pemeriksaan meskipun skor total memenuhi ambang."
        elif check.get("excluded"):
            impact = "Tidak dinilai. Skor dari 96 poin lainnya disesuaikan ke skala 100."
        elif check["kind"] == "weighted":
            impact = f"Menyumbang {check['points']}/{check['max_points']} poin; bukan penggagal wajib tersendiri."
        else:
            impact = "Syarat wajib pada parameter ini terpenuhi."
        observations = [{"field": key, "value": fields.get(key), "reading": evidence.get(key)}
                        for key in keys if fields.get(key) is not None or key in evidence]
        item = {"code": code, "label": check["label"], "status": check["status"],
                "passed": check["passed"], "detail": check["detail"], "rule": rule,
                "impact": impact, "evidence": observations, "blocking": blocking,
                "action": ACTIONS.get(code, "Periksa atau lengkapi informasi terkait pada berkas asli.") if check["status"] != "pass" else None}
        if code == "issuer_consistency":
            item["location_relationship"] = signals.get("issuer_location")
        if code == "facility_lookup":
            item["lookup"] = signals.get("directory_lookup") or {}
        if code == "doctor_lookup":
            dl = signals.get("directory_lookup") or {}
            item["lookup"] = {
                "doctor_confidence": check.get("confidence"),
                "doctor_lookup_status": dl.get("doctor_lookup_status") or "unverified",
                "doctor_lookup_enabled": dl.get("doctor_lookup_enabled"),
                "doctor_lookup_provider": dl.get("doctor_lookup_provider"),
                "doctor_matched_record": dl.get("doctor_matched_record"),
                "doctor_lookup_attempts": dl.get("doctor_lookup_attempts") or [],
                "doctor_evidence": dl.get("doctor_evidence") or [],
                "doctor_checked_at": dl.get("doctor_checked_at"),
                "doctor_search_incomplete": bool(dl.get("doctor_search_incomplete")),
            }
        if code == "ai_detection":
            item["scope"] = (signals.get("ai_detection") or {}).get("limitation")
        result.append(item)
    return result
