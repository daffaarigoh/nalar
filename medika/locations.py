"""Contextual relationships for issue locations; never replaces directory matching."""
from __future__ import annotations

import re

from .directory import normalize_text, normalize_location, location_matches

VERSION = "issue-location-context-v1"
_DIRECTIONS = {"utara", "selatan", "timur", "barat", "pusat"}
_JAKARTA = {"jakarta " + direction for direction in _DIRECTIONS} | {"kepulauan seribu"}
_METRO = _JAKARTA | {"jakarta", "tangerang", "tangerang selatan", "depok", "bogor", "bekasi"}
_KNOWN = _METRO | {"bandung", "surabaya", "semarang", "yogyakarta", "medan", "makassar",
                   "denpasar", "palembang", "malang", "metro", "bandar lampung"}


def place(value: str | None) -> str:
    value = normalize_location(value or "")
    value = re.sub(r"\b(?:provinsi|kota|kabupaten|administrasi)\b", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    if value in {"dki", "dki jakarta", "dk jakarta", "daerah khusus jakarta",
                 "daerah khusus ibukota jakarta", "daerah khusus ibu kota jakarta"}:
        return "jakarta"
    if value in {"diy", "di yogyakarta", "d i yogyakarta", "daerah istimewa yogyakarta"}:
        return "yogyakarta"
    return value


def issuance_relationship(issue: str | None, facility: str | None, address: str = "",
                          *, reference_province: str = "") -> dict:
    """Broader issue labels are compatible; locality alone does not establish identity.

    The metro set is an acceptance-policy context, not a claim that its cities
    are the same administrative unit, adjacent, or branches of one facility.
    Unknown relationships remain nonblocking supporting notes.
    """
    left, right = place(issue), place(facility)
    relation, detail, blocking = "unavailable", "Lokasi pembanding belum lengkap.", False
    if not right and address:
        candidates = [name for name in _KNOWN if re.search(r"\b" + re.escape(name) + r"\b", place(address))]
        if candidates:
            right = max(candidates, key=len)
    if left and right:
        explicit_units_differ = (("kabupaten" in normalize_text(issue or "") and "kota" in normalize_text(facility or ""))
                                 or ("kota" in normalize_text(issue or "") and "kabupaten" in normalize_text(facility or "")))
        if left == right and not explicit_units_differ:
            relation, detail = "same", "Penyebutan lokasi sama setelah normalisasi singkatan."
        elif (left == "jakarta" and right in _JAKARTA) or (right == "jakarta" and left in _JAKARTA):
            relation, detail = "broader_region", "Jakarta dan wilayah administrasinya kompatibel sebagai penyebutan umum–khusus."
        elif reference_province and left == place(reference_province):
            relation, detail = "broader_region", "Tempat penerbitan menyebut provinsi yang tercatat pada referensi fasilitas."
        elif left in _METRO and right in _METRO or left == right:
            relation, detail = "regional_context", "Wilayah tidak identik; konteks lokasi penerbitan dapat berbeda dari alamat fasilitas. Hubungan cabang belum dibuktikan."
        elif location_matches(issue or "", facility or "", candidate_address=address):
            relation, detail = "same", "Lokasi tertulis didukung alamat fasilitas."
        elif left in _KNOWN and right in _KNOWN:
            relation, detail, blocking = "distant_conflict", "Dua lokasi spesifik berbeda dan tidak mempunyai hubungan wilayah yang didukung aturan ini.", True
        else:
            relation, detail = "unresolved_difference", "Perbedaan lokasi belum cukup didukung untuk menjadi penggagal; tidak diasumsikan sebagai cabang atau fasilitas yang sama."
    return {"version": VERSION, "relation": relation, "blocking": blocking,
            "issue_location": issue, "facility_location": facility or address or None,
            "normalized_issue": left or None, "normalized_facility": right or None, "detail": detail}
