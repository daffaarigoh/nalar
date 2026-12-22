"""Score the external facility search independently from document consistency."""
from __future__ import annotations


def facility_assessment(lookup: dict, facility_name: str | None) -> dict:
    state = lookup.get("facility_status") or "unverified"
    record = lookup.get("matched_record") if isinstance(lookup.get("matched_record"), dict) else {}
    known_states = {"unverified", "not_found", "matched", "matched_live", "matched_region", "matched_name_only",
                    "reference_conflict", "city_mismatch", "lookup_error", "quota_exceeded", "out_of_scope"}
    if state not in known_states or (state in {"matched", "matched_live", "matched_region", "matched_name_only"} and not record.get("official_name")):
        state = "lookup_error"
    attempts = lookup.get("lookup_attempts") if isinstance(lookup.get("lookup_attempts"), list) else []
    attempt_source = attempts[-1].get("provider") if attempts and isinstance(attempts[-1], dict) else None
    source = record.get("source") or lookup.get("lookup_provider") or attempt_source or lookup.get("requested_provider")
    if source in {None, "google_places_live", "google_places"}:
        provider = "Google Places"
    elif source in {"web_search_live", "web_search"}:
        provider = "Web Search Internal"
    else:
        provider = "referensi fasilitas"
    name = record.get("official_name") or facility_name or "fasilitas"
    location = ", ".join(filter(None, [record.get("city"), record.get("province")]))
    found = name + (f" ({location})" if location else "")
    action = None
    if not facility_name:
        points, status, assessment, detail = 0, "partial", "Belum diperiksa", "Nama fasilitas belum terbaca untuk digunakan dalam pencarian."
        action = "Perjelas nama fasilitas pada kop surat."
    elif lookup.get("lookup_enabled") is False:
        points, status, assessment, detail = 0, "partial", "Tidak dijalankan", "Pencarian fasilitas tidak diaktifkan pada pemeriksaan ini."
    elif state in {"matched", "matched_live"} and record.get("official_name"):
        points, status, assessment = 4, "pass", "Ditemukan"
        detail = f"Nama dan lokasi fasilitas cocok dengan {provider}: {found}."
    elif state == "matched_region":
        points, status, assessment = 3, "partial", "Wilayah umum cocok"
        detail = f"Nama fasilitas ditemukan di {provider}: {found}. Wilayah umum cocok; kota spesifik belum terkonfirmasi."
    elif state == "matched_name_only":
        points, status, assessment = 2, "partial", "Nama cocok"
        detail = f"Nama fasilitas ditemukan di {provider}: {found}. Data lokasi belum cukup untuk mencocokkan kota."
    elif state in {"reference_conflict", "city_mismatch"}:
        points, status, assessment = 0, "fail", "Lokasi berbeda"
        detail = f"Nama fasilitas ditemukan di {provider}: {found}. Lokasinya belum cocok dengan yang tertulis pada surat."
        action = "Periksa penulisan alamat dan kemungkinan lokasi cabang."
    elif state == "lookup_error":
        points, status, assessment = 0, "partial", "Layanan terganggu"
        detail = f"Pencarian fasilitas terganggu oleh akses, jaringan, atau format respons {provider}. Hasil pencarian belum tersedia."
        action = "Coba pemeriksaan kembali setelah layanan pencarian tersedia."
    elif state == "quota_exceeded":
        points, status, assessment = 0, "partial", "Kuota tercapai"
        detail = f"Batas kuota pencarian {provider} tercapai; fasilitas belum diperiksa melalui layanan ini."
    elif state == "out_of_scope":
        points, status, assessment = 0, "partial", "Di luar cakupan"
        detail = "Lokasi fasilitas berada di luar cakupan pencarian yang diaktifkan server."
    elif lookup.get("lookup_enabled") or lookup.get("lookup_attempts"):
        points, status, assessment = 0, "fail", "Tidak ditemukan"
        detail = f"Pencarian {provider} belum menemukan kecocokan nama dan lokasi untuk {facility_name}."
        action = "Periksa nama dan alamat fasilitas yang terbaca pada surat."
    else:
        points, status, assessment = 0, "partial", "Belum diperiksa"
        detail = "Hasil pencarian fasilitas belum tersedia pada pemeriksaan ini."
    return {"points": points, "status": status, "assessment": assessment, "detail": detail,
            "action": action, "lookup_status": state, "lookup_provider": source}
