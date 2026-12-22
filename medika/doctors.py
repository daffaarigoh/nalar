"""Score the external doctor-facility search independently from document consistency."""
from __future__ import annotations


def doctor_assessment(lookup: dict, doctor_name: str | None, facility_name: str | None) -> dict:
    state = lookup.get("doctor_lookup_status") or "unverified"
    record = lookup.get("doctor_matched_record") if isinstance(lookup.get("doctor_matched_record"), dict) else {}
    known_states = {
        "unverified", "medical_education", "name_only", "identity_uncertain",
        "not_found",
        "matched_at_facility",
        "affiliation_indication",
        "doctor_found_unlinked",
        "insufficient_name",
        "lookup_error",
        "quota_exceeded",
    }
    if state not in known_states or (
        state in {"matched_at_facility", "affiliation_indication", "doctor_found_unlinked", "medical_education", "name_only"}
        and not (record.get("matched_title") or record.get("matched_snippet"))
    ):
        state = "lookup_error"
    if state == "not_found" and lookup.get("doctor_search_incomplete"):
        state = "lookup_error"
    # Older saved runs used this status for snippet co-occurrence alone.
    location = record.get("location_status")
    if state == "matched_at_facility" and not (
        record.get("evidence_level") == "official_page" and record.get("source_url")
        and record.get("page_status") == "read"
        and record.get("facility_matched") is not False
        and record.get("specialty_status") != "conflict"
        and (location == "matched" or (location == "unknown" and record.get("facility_matched") is True))
        and not record.get("source_stale")
    ):
        state = "affiliation_indication"

    attempts = lookup.get("doctor_lookup_attempts") if isinstance(lookup.get("doctor_lookup_attempts"), list) else []
    attempt_source = attempts[-1].get("provider") if attempts and isinstance(attempts[-1], dict) else None
    source = record.get("source") or lookup.get("doctor_lookup_provider") or attempt_source
    provider = "Web Search Internal"
    matched_title = str(record.get("matched_title") or "").strip()
    title_note = f" Sumber ringkas: {matched_title}." if matched_title else ""
    action = None

    if not doctor_name or not facility_name:
        points, status, assessment = 0, "partial", "Belum diperiksa"
        detail = "Nama dokter atau fasilitas belum lengkap untuk pencarian keberadaan dokter."
        action = "Perjelas nama dokter dan fasilitas pada surat."
    elif lookup.get("doctor_lookup_enabled") is False:
        points, status, assessment = 0, "partial", "Tidak dijalankan"
        detail = f"Pencarian keberadaan dokter melalui {provider} tidak diaktifkan pada pemeriksaan ini."
    elif state == "matched_at_facility":
        points, status, assessment = 4, "pass", "Tercantum pada sumber resmi"
        structure = record.get("evidence_structure")
        finding = (
            f"Nama {doctor_name} cocok dengan entri pada tabel jadwal dokter {facility_name}."
            if structure == "schedule_row" else
            f"Nama {doctor_name} cocok dengan entri pada kartu dokter {facility_name}."
            if structure == "doctor_card" else
            f"Nama {doctor_name} tercantum pada daftar dokter di halaman cabang {facility_name}."
            if structure == "doctor_heading" else
            f"Halaman sumber resmi mencantumkan dokter yang cocok dengan nama {doctor_name} terkait praktik di {facility_name}."
        )
        location_note = "Lokasi faskes cocok." if location == "matched" else "Kecocokan kota belum dapat ditentukan."
        detail = (
            f"{finding} {location_note}{title_note} "
            "Ini belum memastikan dokter bertugas pada tanggal surat, menerbitkan surat, atau memiliki STR/SIP aktif."
        )
        if source == "public_directory":
            detail += " Medika menggunakan salinan halaman resmi yang diperiksa dalam 24 jam terakhir."
        if not record.get("source_date"):
            detail += " Tanggal pembaruan sumber tidak tersedia."
    elif state == "affiliation_indication":
        points, status, assessment = 3, "partial", "Indikasi keterkaitan di web"
        detail = (
            f"Hasil web menyebut {doctor_name} bersama {facility_name}.{title_note} "
            "Tempat praktik belum terkonfirmasi dari sumber resmi yang sesuai dan terkini."
        )
        action = "Periksa sumber asli dan konfirmasikan ke faskes bila diperlukan."
    elif state == "doctor_found_unlinked":
        points, status, assessment = 3, "partial", "Profil dokter ditemukan"
        is_primary_clinic = any(tok in (facility_name or "").casefold() for tok in ("klinik", "puskesmas"))
        clinic_note = (
            " Daftar dokter pada klinik atau puskesmas mungkin belum tersedia secara daring."
            if is_primary_clinic
            else ""
        )
        detail = (
            f"{provider} menemukan profil tenaga medis untuk {doctor_name}, namun keterkaitan dengan "
            f"{facility_name} belum muncul pada hasil pencarian.{title_note}{clinic_note}"
        )
        action = "Periksa kecocokan tempat praktik dokter (dokter dapat berpraktik di lebih dari satu faskes)."
    elif state == "medical_education":
        points, status, assessment = 2, "partial", "Jejak pendidikan kedokteran"
        detail = (f"Nama {doctor_name} muncul dalam konteks pendidikan kedokteran atau kedokteran gigi."
                  f"{title_note} Identitas dan profesi dokter belum terkonfirmasi.")
        action = "Pastikan identitas dan profesi melalui registrasi tenaga medis atau faskes."
    elif state == "name_only":
        points, status, assessment = 1, "partial", "Hanya nama ditemukan"
        detail = f"Nama lengkap muncul di sumber publik.{title_note} Bisa jadi orang lain dengan nama yang sama."
        action = "Periksa identitas dan profesi dokter secara manual."
    elif state == "identity_uncertain":
        points, status, assessment = 0, "partial", "Identitas belum jelas"
        detail = "Nama pada sumber belum cukup jelas untuk mengaitkannya dengan orang pada surat."
        action = "Periksa kembali ejaan nama dan sumber."
    elif state == "insufficient_name":
        points, status, assessment = 0, "partial", "Nama terlalu singkat"
        detail = f"Nama dokter ({doctor_name}) terlalu singkat untuk dicocokkan secara aman di pencarian web."
        action = "Lampirkan surat dengan nama lengkap dokter jika diperlukan verifikasi tambahan."
    elif state == "lookup_error":
        points, status, assessment = 0, "partial", "Layanan terganggu"
        detail = f"Pencarian keberadaan dokter terganggu oleh jaringan atau format respons {provider}. Hasil pencarian belum tersedia."
        if any(isinstance(a, dict) and a.get("status") in {"budget_exhausted", "queue_timeout"} for a in attempts):
            assessment = "Pencarian belum selesai"
            detail = "Waktu pemeriksaan habis sebelum semua pencarian dokter dapat dijalankan."
        action = "Coba pemeriksaan kembali setelah layanan pencarian tersedia."
    elif state == "quota_exceeded":
        points, status, assessment = 0, "partial", "Kuota tercapai"
        detail = f"Batas kuota pencarian {provider} tercapai; keberadaan dokter belum diperiksa."
    elif state == "not_found":
        points, status, assessment = 0, "partial", "Belum ditemukan di web"
        detail = (
            f"Pencarian {provider} belum menemukan jejak publik untuk {doctor_name} di {facility_name}. "
            "Hasil kosong bukan bukti bahwa dokter tidak ada atau surat palsu."
        )
        action = "Lakukan pengecekan manual bila diperlukan, terutama untuk surat yang meragukan."
    else:
        points, status, assessment = 0, "partial", "Belum diperiksa"
        detail = "Hasil pencarian keberadaan dokter belum tersedia pada pemeriksaan ini."

    if lookup.get("doctor_search_incomplete") and state not in {"lookup_error", "quota_exceeded"}:
        detail += " Sebagian pencarian terganggu; lihat jejak layanan."
    if record and not record.get("source_url"):
        detail += " URL sumber asli belum tersedia; bukti terbatas pada cuplikan pencarian."
    assessed = bool(doctor_name and facility_name and lookup.get("doctor_lookup_enabled") is not False
                    and state in {"matched_at_facility", "affiliation_indication", "doctor_found_unlinked",
                                  "medical_education", "name_only", "not_found"})
    return {
        "confidence": points * 25 if assessed else None,
        "points": points,
        "status": status,
        "assessment": assessment,
        "detail": detail,
        "action": action,
        "lookup_status": state,
        "lookup_provider": source,
    }
