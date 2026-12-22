from __future__ import annotations

import difflib
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]
    ZoneInfoNotFoundError = Exception  # type: ignore[assignment]

import httpx

from .config import Settings
from .public_directory import PublicDirectory
from .doctor_identity import assess_candidates, search_identity, snippet_identity, strongest_identity
from .doctor_sources import (
    BRANCH_ROSTERS, DEFAULT_OFFICIAL_ROSTERS, DEFAULT_OFFICIAL_SOURCES, FACILITY_AUTHORITY_DOMAIN, FACILITY_AUTHORITY_INDEX, JAKARTA_HEALTH_INDEX,
    facility_website_urls, government_doctor_domain, is_doctor_roster_link, is_facility_authority_profile, linked_doctor_rosters,
    official_domain, public_doctor_search_url, read_public_page, resolve_google_url, source_url,
)

logger = logging.getLogger("medika.directory")

INDONESIA_SCOPE = "indonesia"
JABODETABEK_SCOPE = "jabodetabek"
JABODETABEK_TOP_LEFT = (-5.45, 106.35)
JABODETABEK_BTM_RIGHT = (-6.75, 107.25)

_JABODETABEK_PLACES = frozenset({
    "jakarta",
    "jakarta pusat",
    "jakarta selatan",
    "jakarta barat",
    "jakarta timur",
    "jakarta utara",
    "kepulauan seribu",
    "dki jakarta",
    "dk jakarta",
    "depok",
    "tangerang",
    "tangerang selatan",
    "bekasi",
    "bogor",
})

_JABODETABEK_PROVINCES = frozenset({"dki jakarta", "jakarta", "dk jakarta"})
_BROAD_PROVINCES = frozenset({"jawa barat", "banten", "indonesia"})

_DKI_DISTRICT_TO_CITY: dict[str, str] = {
    # Jakarta Pusat (8)
    "cempaka putih": "Jakarta Pusat",
    "gambir": "Jakarta Pusat",
    "johar baru": "Jakarta Pusat",
    "kemayoran": "Jakarta Pusat",
    "menteng": "Jakarta Pusat",
    "sawah besar": "Jakarta Pusat",
    "senen": "Jakarta Pusat",
    "tanah abang": "Jakarta Pusat",
    # Jakarta Utara (6)
    "cilincing": "Jakarta Utara",
    "kelapa gading": "Jakarta Utara",
    "koja": "Jakarta Utara",
    "pademangan": "Jakarta Utara",
    "penjaringan": "Jakarta Utara",
    "tanjung priok": "Jakarta Utara",
    # Jakarta Barat (8)
    "cengkareng": "Jakarta Barat",
    "grogol petamburan": "Jakarta Barat",
    "kalideres": "Jakarta Barat",
    "kebon jeruk": "Jakarta Barat",
    "kembangan": "Jakarta Barat",
    "palmerah": "Jakarta Barat",
    "taman sari": "Jakarta Barat",
    "tamansari": "Jakarta Barat",
    "tambora": "Jakarta Barat",
    # Jakarta Selatan (10)
    "cilandak": "Jakarta Selatan",
    "jagakarsa": "Jakarta Selatan",
    "kebayoran baru": "Jakarta Selatan",
    "kebayoran lama": "Jakarta Selatan",
    "mampang prapatan": "Jakarta Selatan",
    "pancoran": "Jakarta Selatan",
    "pasar minggu": "Jakarta Selatan",
    "pesanggrahan": "Jakarta Selatan",
    "setiabudi": "Jakarta Selatan",
    "setia budi": "Jakarta Selatan",
    "tebet": "Jakarta Selatan",
    # Jakarta Timur (10)
    "cakung": "Jakarta Timur",
    "cipayung": "Jakarta Timur",
    "ciracas": "Jakarta Timur",
    "duren sawit": "Jakarta Timur",
    "jatinegara": "Jakarta Timur",
    "kramat jati": "Jakarta Timur",
    "kramatjati": "Jakarta Timur",
    "makasar": "Jakarta Timur",
    "makassar": "Jakarta Timur",
    "matraman": "Jakarta Timur",
    "pasar rebo": "Jakarta Timur",
    "pulo gadung": "Jakarta Timur",
    "pulogadung": "Jakarta Timur",
    # Kepulauan Seribu (2)
    "kepulauan seribu utara": "Kepulauan Seribu",
    "kepulauan seribu selatan": "Kepulauan Seribu",
}
_DKI_DISTRICT_PATTERNS = tuple(
    (re.compile(r"\b" + re.escape(district) + r"\b"), city_name)
    for district, city_name in sorted(_DKI_DISTRICT_TO_CITY.items(), key=lambda item: len(item[0]), reverse=True)
)

_ABBREVIATIONS: dict[str, str] = {
    "rs": "rumah sakit",
    "rsu": "rumah sakit umum",
    "rsud": "rumah sakit umum daerah",
    "rsup": "rumah sakit umum pusat",
    "rsupn": "rumah sakit umum pusat nasional",
    "rsia": "rumah sakit ibu anak",
    "rsb": "rumah sakit bersalin",
    "rsj": "rumah sakit jiwa",
    "rsk": "rumah sakit khusus",
    "pusk": "puskesmas",
    "kab": "kabupaten",
    "adm": "administrasi",
    "tangsel": "tangerang selatan",
    "jaksel": "jakarta selatan",
    "jakpus": "jakarta pusat",
    "jakbar": "jakarta barat",
    "jaktim": "jakarta timur",
    "jakut": "jakarta utara",
    "dkijakarta": "dki jakarta",
    "yogya": "yogyakarta",
    "jogja": "yogyakarta",
    "diy": "yogyakarta",
    "jabar": "jawa barat",
    "jateng": "jawa tengah",
    "jatim": "jawa timur",
    "sumut": "sumatera utara",
    "sumsel": "sumatera selatan",
    "sulsel": "sulawesi selatan",
    "kaltim": "kalimantan timur",
    "sby": "surabaya",
    "bdg": "bandung",
    "smg": "semarang",
    "mdn": "medan",
    "mks": "makassar",
    "plg": "palembang",
    "dps": "denpasar",
    "mlg": "malang",
    "pku": "pekanbaru",
    "bpp": "balikpapan",
}

_FACILITY_STOPWORDS = frozenset({
    "rumah", "sakit", "umum", "daerah", "pusat", "nasional", "ibu", "dan", "anak",
    "khusus", "klinik", "pratama", "utama", "puskesmas", "balai", "pengobatan",
    "hospital", "hospitals", "clinic",
    "kota", "kabupaten", "administrasi", "provinsi", "indonesia", "pt", "yayasan",
    "dr", "dokter", "prof", "h", "hj", "kh",
})

_LOCATION_SUFFIX_TOKENS = frozenset({
    "jakarta", "depok", "bekasi", "bogor", "tangerang",
    "selatan", "utara", "timur", "barat", "pusat",
    "surabaya", "bandung", "semarang", "yogyakarta", "medan",
    "makassar", "denpasar", "palembang", "malang", "sleman",
})

_SUBUNIT_TOKENS = frozenset({
    "igd", "ugd", "poli", "poliklinik", "gedung", "ruang", "instalasi",
    "nicu", "icu", "laboratorium", "lab", "gerbang", "frontdesk",
    "lobby", "parkiran", "rawat",
})

_CITY_STOPWORDS = frozenset({"kota", "kabupaten", "administrasi", "provinsi", "daerah", "khusus"})
_ADMIN_NOISE_RE = re.compile(r"\b(?:kota|kabupaten|administrasi|provinsi|daerah|khusus|ibukota|ibu)\b")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_JABODETABEK_PATTERNS = tuple(re.compile(r"\b" + re.escape(place) + r"\b") for place in _JABODETABEK_PLACES)

_MEDICAL_TITLE_RE = re.compile(r"\b(?:dr|drg|prof\.?\s*dr)\b|\bsp\.[a-z]{1,6}\b", re.IGNORECASE)
_SIP_PATTERN_RE = re.compile(r"[a-z0-9]{2,}(?:[./-][a-z0-9]{1,}){1,}|^\d{6,}$", re.IGNORECASE)


def _google_billing_now() -> datetime:
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo("America/Los_Angeles"))
        except ZoneInfoNotFoundError:
            pass
    return datetime.now(timezone(timedelta(hours=-8)))


def _billing_month_iso() -> str:
    return _google_billing_now().strftime("%Y-%m")


def _billing_day_iso() -> str:
    return _google_billing_now().strftime("%Y-%m-%d")


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.parent / (".pending-" + secrets.token_hex(8))
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def normalize_text(text: str) -> str:
    """Normalize Indonesian facility/city text and expand common abbreviations."""
    raw = re.sub(r"[^a-z0-9]+", " ", (text or "").casefold()).strip()
    if not raw:
        return ""
    tokens: list[str] = []
    for tok in raw.split():
        expanded = _ABBREVIATIONS.get(tok, tok)
        tokens.extend(expanded.split())
    return " ".join(tokens)


def core_tokens(text: str, stopwords: frozenset[str] = _FACILITY_STOPWORDS) -> list[str]:
    norm = normalize_text(text)
    return [tok for tok in norm.split() if tok not in stopwords and len(tok) >= 2]


def normalize_location(text: str) -> str:
    """Normalize bilingual administrative labels without changing facility names."""
    aliases = {"north": "utara", "south": "selatan", "east": "timur",
               "west": "barat", "central": "pusat", "city": "kota",
               "regency": "kabupaten"}
    return " ".join(aliases.get(token, token) for token in normalize_text(text).split())


def _clean_admin_text(text: str) -> str:
    norm = normalize_location(text)
    if not norm:
        return ""
    cleaned = _ADMIN_NOISE_RE.sub(" ", norm)
    return re.sub(r"\s+", " ", cleaned).strip()


def _matches_jabodetabek_token(cleaned_text: str) -> bool:
    if not cleaned_text:
        return False
    return any(pattern.search(cleaned_text) for pattern in _JABODETABEK_PATTERNS)


def is_in_jabodetabek(city: str = "", province: str = "", address: str = "") -> bool:
    """Return True if the city, DKI Jakarta province, or address segment falls in Jabodetabek."""
    clean_city = _clean_admin_text(city)
    if _matches_jabodetabek_token(clean_city):
        return True
    clean_prov = _clean_admin_text(province)
    if clean_prov in _JABODETABEK_PROVINCES:
        return True
    if clean_city and clean_city not in _BROAD_PROVINCES:
        return False
    for segment in (address or "").split(","):
        clean_seg = _clean_admin_text(segment)
        if not clean_seg or clean_seg.startswith(("jl ", "jalan ")):
            continue
        if _matches_jabodetabek_token(clean_seg):
            return True
    return False


def is_explicitly_outside_jabodetabek(city: str | None) -> bool:
    """Return True when an explicit city is outside Jabodetabek (skipping unnecessary live calls)."""
    if not city or not city.strip():
        return False
    clean_city = _clean_admin_text(city)
    if not clean_city or clean_city in _BROAD_PROVINCES:
        return False
    return not is_in_jabodetabek(city=city)


def facility_similarity(
    query_name: str,
    candidate_name: str,
    *,
    candidate_address: str = "",
    candidate_city: str = "",
    candidate_province: str = "",
) -> float:
    """Score similarity between two facility names (0.0..1.0), optionally matching branch area tokens in address."""
    norm_q = normalize_text(query_name)
    norm_c = normalize_text(candidate_name)

    def category(value: str) -> str | None:
        for prefix, kind in (("rumah sakit", "hospital"), ("klinik", "clinic"), ("puskesmas", "health_center")):
            if value.startswith(prefix + " "):
                return kind
        if re.search(r"\bhospitals?\b", value):
            return "hospital"
        if re.search(r"\bclinic\b", value):
            return "clinic"
        return None

    q_kind, c_kind = category(norm_q), category(norm_c)
    if q_kind and c_kind and q_kind != c_kind:
        return 0.0
    if not norm_q or not norm_c:
        return 0.0
    if norm_q == norm_c:
        return 1.0

    q_core = core_tokens(query_name, _FACILITY_STOPWORDS)
    c_core = core_tokens(candidate_name, _FACILITY_STOPWORDS)
    if not q_core or not c_core:
        return difflib.SequenceMatcher(None, norm_q, norm_c).ratio() * 0.85

    q_str = " ".join(q_core)
    c_str = " ".join(c_core)
    if q_str == c_str:
        return 0.98

    q_set = {t for t in q_core if len(t) >= 3}
    c_set = {t for t in c_core if len(t) >= 3}
    overlap = (len(q_set & c_set) / max(len(q_set), len(c_set))) if (q_set and c_set) else 0.0
    seq = difflib.SequenceMatcher(None, q_str, c_str).ratio()

    if q_set and q_set <= c_set and len(q_set) >= 2:
        return max(0.92, seq, overlap)
    if c_set and c_set <= q_set and len(c_set) >= 2:
        return max(0.92, seq, overlap)
    if len(q_core) != len(c_core):
        shorter, longer = (q_core, c_core) if len(q_core) < len(c_core) else (c_core, q_core)
        trimmed = [tok for tok in longer if tok not in _LOCATION_SUFFIX_TOKENS]
        if trimmed and trimmed == shorter and any(tok not in _LOCATION_SUFFIX_TOKENS for tok in shorter):
            return max(0.92, seq, overlap)
    base_score = max(seq, overlap * 0.95)
    if base_score < 0.84 and (candidate_address or candidate_city or candidate_province):
        addr_tokens = set(_TOKEN_RE.findall(normalize_location(f"{candidate_address} {candidate_city} {candidate_province}")))
        if addr_tokens:
            def _is_loc_token(tok: str) -> bool:
                return tok in _LOCATION_SUFFIX_TOKENS or (len(tok) >= 4 and tok in addr_tokens)

            q_brand = [tok for tok in q_core if not _is_loc_token(tok)]
            c_brand = [tok for tok in c_core if not _is_loc_token(tok)]
            q_loc = [tok for tok in q_core if _is_loc_token(tok)]
            c_loc = [tok for tok in c_core if _is_loc_token(tok)]
            c_loc_set = set(c_loc)
            if (
                q_brand
                and c_brand
                and q_brand == c_brand
                and (len(q_brand) > 1 or len(q_brand[0]) >= 4)
                and (q_loc or c_loc)
                and all(tok in addr_tokens for tok in q_loc if tok not in c_loc_set)
            ):
                return max(base_score, 0.90)
    return base_score


_QUERY_SEPARATOR_RE = re.compile(r"(?:\s+[-–—/|]+\s+|[-–—/|]{2,}|\s*[–—/|]\s*)")


def _sanitize_search_query(facility_name: str, city: str | None = None) -> str:
    """Strip punctuation dividers such as ' - ' that cause empty Google Places responses, while preserving intra-word hyphens."""
    parts = [p.strip() for p in (facility_name, city) if isinstance(p, str) and p.strip()]
    joined = _QUERY_SEPARATOR_RE.sub(" ", " ".join(parts))
    return re.sub(r"\s+", " ", joined).strip()


def location_matches(query_location: str, candidate_city: str, candidate_province: str = "", candidate_address: str = "") -> bool:
    """Return True if the query city/address aligns with the directory city/province/address."""
    q_norm, c_norm = normalize_location(query_location), normalize_location(candidate_city)
    q_tokens = set(core_tokens(q_norm, _CITY_STOPWORDS))
    c_tokens = set(core_tokens(c_norm, _CITY_STOPWORDS))
    if not q_tokens:
        return False
    # City and regency with the same name are separate administrative regions.
    if ("kabupaten" in q_norm and "kota" in c_norm) or ("kota" in q_norm and "kabupaten" in c_norm):
        return False
    directions = {"utara", "selatan", "timur", "barat", "tengah", "pusat"}
    if c_tokens:
        if (q_tokens & directions) != (c_tokens & directions):
            return False
        if q_tokens == c_tokens:
            return True
        # A full address can contain a complete city, but shared fragments cannot.
        if c_tokens <= q_tokens and len(q_tokens) > len(c_tokens):
            return True
        return False
    address_tokens = set(core_tokens(normalize_location(candidate_address), _CITY_STOPWORDS))
    return bool(address_tokens and q_tokens <= address_tokens)


class PlacesQuotaGuard:
    """Atomic monthly and daily counter in runtime/directory/quota.json aligned to Google billing Pacific Time."""

    def __init__(self, runtime_dir: Path):
        self.path = runtime_dir / "directory" / "quota.json"
        self._lock = threading.RLock()

    def _load_state(self) -> dict[str, Any]:
        month = _billing_month_iso()
        day = _billing_day_iso()
        month_counts: dict[str, int] = {}
        day_counts: dict[str, int] = {}
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("month") == month:
                    raw_month = data.get("month_counts")
                    if isinstance(raw_month, dict):
                        month_counts = {
                            str(k): max(0, int(v))
                            for k, v in raw_month.items()
                            if isinstance(v, (int, float))
                        }
                    if data.get("date") == day:
                        raw_day = data.get("day_counts")
                        if isinstance(raw_day, dict):
                            day_counts = {
                                str(k): max(0, int(v))
                                for k, v in raw_day.items()
                                if isinstance(v, (int, float))
                            }
            except (OSError, ValueError, TypeError):
                pass
        return {
            "month": month,
            "month_counts": month_counts,
            "date": day,
            "day_counts": day_counts,
        }

    def used_monthly(self, provider: str) -> int:
        with self._lock:
            return int(self._load_state()["month_counts"].get(provider, 0))

    def used_daily(self, provider: str) -> int:
        with self._lock:
            return int(self._load_state()["day_counts"].get(provider, 0))

    def remaining_monthly(self, provider: str, limit: int) -> int:
        cap = max(0, int(limit))
        return max(0, cap - self.used_monthly(provider))

    def remaining_daily(self, provider: str, limit: int) -> int:
        cap = max(0, int(limit))
        return max(0, cap - self.used_daily(provider))

    def consume(self, provider: str, *, monthly_limit: int, daily_limit: int) -> bool:
        with self._lock:
            monthly_cap = max(0, int(monthly_limit))
            daily_cap = max(0, int(daily_limit))
            state = self._load_state()
            cur_month = int(state["month_counts"].get(provider, 0))
            cur_day = int(state["day_counts"].get(provider, 0))
            if monthly_cap <= 0 or cur_month >= monthly_cap:
                return False
            if daily_cap <= 0 or cur_day >= daily_cap:
                return False
            state["month_counts"][provider] = cur_month + 1
            state["day_counts"][provider] = cur_day + 1
            _atomic_write_json(self.path, state)
            return True


def _extract_google_address(components: Any) -> dict[str, str]:
    """Extract normalized Indonesian address components from Google Places API (New) addressComponents."""
    info = {
        "country_code": "",
        "country_name": "",
        "province": "",
        "admin_level_2": "",
        "locality": "",
        "admin_level_3": "",
        "sublocality": "",
    }
    if not isinstance(components, list):
        return info
    for comp in components:
        if not isinstance(comp, dict):
            continue
        types = {str(t).strip() for t in (comp.get("types") or []) if str(t).strip()}
        long_text = str(comp.get("longText") or "").strip()
        short_text = str(comp.get("shortText") or "").strip()
        if "country" in types:
            if not info["country_code"] and short_text:
                info["country_code"] = short_text
            if not info["country_name"] and long_text:
                info["country_name"] = long_text
        if "administrative_area_level_1" in types and not info["province"] and long_text:
            info["province"] = long_text
        if "administrative_area_level_2" in types and not info["admin_level_2"] and long_text:
            info["admin_level_2"] = long_text
        if "locality" in types and not info["locality"] and long_text:
            info["locality"] = long_text
        if "administrative_area_level_3" in types and not info["admin_level_3"] and long_text:
            info["admin_level_3"] = long_text
        if "sublocality_level_1" in types and long_text:
            info["sublocality"] = long_text
        elif "sublocality" in types and not info["sublocality"] and long_text:
            info["sublocality"] = long_text
    return info


class GooglePlacesAdapter:
    """Privacy-preserving live lookup via Google Places API (New) Text Search Pro."""

    URL = "https://places.googleapis.com/v1/places:searchText"
    # Strictly locked to Text Search Pro fields (5,000 free requests/month); never add Enterprise fields or '*'.
    FIELD_MASK = "places.id,places.displayName,places.formattedAddress,places.addressComponents,places.primaryType,places.types"
    _ALLOWED_PLACE_TYPES = frozenset({
        "hospital", "general_hospital", "medical_clinic", "medical_center",
        "doctor", "dentist", "dental_clinic", "medical_lab",
        "physiotherapist", "skin_care_clinic", "health",
    })
    _SPECIFIC_HEALTHCARE_TYPES = _ALLOWED_PLACE_TYPES - {"health"}
    _CLINIC_PLACE_TYPES = frozenset({
        "medical_clinic", "doctor", "dentist", "dental_clinic",
        "physiotherapist", "skin_care_clinic",
    })
    _EXCLUDED_PLACE_TYPES = frozenset({
        "pharmacy", "drugstore", "veterinary_care", "pet_store",
        "cafe", "restaurant", "parking", "atm",
    })
    _EXCLUDED_NAME_TOKENS = frozenset({
        "cafetaria", "cafeteria", "kantin", "parkir",
        "parking", "apotek", "pharmacy", "atm",
    })

    def __init__(
        self,
        api_key: str = "",
        *,
        timeout: float = 4.0,
        quota: PlacesQuotaGuard | None = None,
        monthly_limit: int = 4500,
        daily_limit: int = 150,
        scope: str = INDONESIA_SCOPE,
    ):
        self.api_key = (api_key or "").strip()
        self.timeout = timeout
        self.quota = quota
        self.monthly_limit = max(0, int(monthly_limit))
        self.daily_limit = max(0, int(daily_limit))
        self.scope = (scope or INDONESIA_SCOPE).strip().casefold()
        self._client_lock = threading.Lock()
        self._http_client: httpx.Client | None = None

    def _get_http_client(self) -> httpx.Client:
        with self._client_lock:
            if self._http_client is None:
                self._http_client = httpx.Client(
                    follow_redirects=False,
                    trust_env=False,
                    limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
                )
            return self._http_client

    def close(self) -> None:
        with self._client_lock:
            client = self._http_client
            self._http_client = None
        if client is not None:
            client.close()

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def lookup(self, facility_name: str, city: str | None = None) -> tuple[list[dict[str, str]], str | None]:
        clean_name = (facility_name or "").strip()
        if not clean_name:
            return [], None
        if not self.is_configured():
            return [], "not_configured"
        if self.quota is not None and not self.quota.consume(
            "google_places",
            monthly_limit=self.monthly_limit,
            daily_limit=self.daily_limit,
        ):
            logger.warning(
                "google_places_quota_exceeded monthly_limit=%d daily_limit=%d",
                self.monthly_limit,
                self.daily_limit,
            )
            return [], "quota_exceeded"

        query = _sanitize_search_query(clean_name, city)
        body: dict[str, Any] = {
            "textQuery": query,
            "regionCode": "ID",
            "languageCode": "id",
            "pageSize": 10,
        }
        if self.scope == JABODETABEK_SCOPE:
            body["locationRestriction"] = {
                "rectangle": {
                    "low": {"latitude": JABODETABEK_BTM_RIGHT[0], "longitude": JABODETABEK_TOP_LEFT[1]},
                    "high": {"latitude": JABODETABEK_TOP_LEFT[0], "longitude": JABODETABEK_BTM_RIGHT[1]},
                }
            }

        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": self.FIELD_MASK,
            "User-Agent": "MedikaFacilityLookup/1.0",
        }

        try:
            if getattr(httpx.Client, "__module__", "").startswith("httpx"):
                response = self._get_http_client().post(
                    self.URL,
                    json=body,
                    headers=headers,
                    timeout=self.timeout,
                )
            else:
                with httpx.Client(timeout=self.timeout, follow_redirects=False, trust_env=False) as client:
                    response = client.post(self.URL, json=body, headers=headers)
            if response.status_code == 429:
                logger.warning("google_places_rate_limited status=429")
                return [], "quota_exceeded"
            if not response.is_success:
                logger.warning("google_places_upstream_error status=%d", response.status_code)
                return [], "upstream_error"
            try:
                payload = response.json()
            except ValueError:
                return [], "schema_error"
        except Exception as exc:
            logger.warning("google_places_request_failed error_type=%s", type(exc).__name__)
            return [], "upstream_error"

        if not isinstance(payload, dict):
            return [], "schema_error"
        if not payload:
            items: list[Any] = []
        elif isinstance(payload.get("places"), list):
            items = payload["places"]
        else:
            return [], "schema_error"

        matches: list[dict[str, str]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            display_name = item.get("displayName") if isinstance(item.get("displayName"), dict) else {}
            candidate_name = str(display_name.get("text") or "").strip()
            if not candidate_name:
                continue
            name_tokens = set(_TOKEN_RE.findall(candidate_name.casefold()))
            if name_tokens & self._EXCLUDED_NAME_TOKENS:
                continue

            primary_type = str(item.get("primaryType") or "").strip().casefold()
            if primary_type in self._EXCLUDED_PLACE_TYPES:
                continue
            raw_types = item.get("types") if isinstance(item.get("types"), list) else []
            place_types = {str(t).strip().casefold() for t in raw_types if str(t).strip()}
            if primary_type:
                place_types.add(primary_type)
            if place_types:
                if not (place_types & self._ALLOWED_PLACE_TYPES):
                    continue
                if (place_types & self._EXCLUDED_PLACE_TYPES) and not (place_types & self._SPECIFIC_HEALTHCARE_TYPES):
                    continue

            addr_info = _extract_google_address(item.get("addressComponents"))
            country_code = addr_info["country_code"].casefold()
            country_name = addr_info["country_name"].casefold()
            if (country_code and country_code != "id") or (country_name and country_name != "indonesia"):
                continue

            city_candidates = [
                addr_info["admin_level_2"],
                addr_info["locality"],
                addr_info["admin_level_3"],
                addr_info["sublocality"],
            ]
            if self.scope == JABODETABEK_SCOPE:
                found_city = next(
                    (c for c in city_candidates if c and _matches_jabodetabek_token(_clean_admin_text(c))),
                    next((c for c in city_candidates if c), ""),
                )
            else:
                found_city = next((c for c in city_candidates if c), "")

            found_province = addr_info["province"]
            formatted_address = str(item.get("formattedAddress") or "").strip()
            subdivision = addr_info["admin_level_3"] or addr_info["sublocality"]
            found_city = _resolve_dki_city(
                found_city,
                found_province,
                subdivision,
                formatted_address,
            )

            if self.scope == JABODETABEK_SCOPE and not is_in_jabodetabek(found_city, found_province, formatted_address):
                continue

            if facility_similarity(
                clean_name,
                candidate_name,
                candidate_address=formatted_address,
                candidate_city=found_city,
                candidate_province=found_province,
            ) < 0.84:
                continue

            has_hospital_type = bool(place_types & {"hospital", "general_hospital"})
            is_clinic = (
                (bool(place_types & self._CLINIC_PLACE_TYPES) and not has_hospital_type)
                or ("klinik" in candidate_name.casefold() and "rumah sakit" not in candidate_name.casefold())
            )
            matches.append({
                "official_name": candidate_name,
                "facility_type": "Klinik" if is_clinic else "RS",
                "city": found_city,
                "province": found_province,
                "address": formatted_address[:280],
                "facility_code": str(item.get("id") or ""),
                "source": "google_places_live",
                "source_authority": "live_places_directory",
            })

        matches.sort(
            key=lambda rec: (
                0 if _is_subunit_candidate(clean_name, rec["official_name"]) else 1,
                facility_similarity(
                    clean_name,
                    rec["official_name"],
                    candidate_address=rec.get("address", ""),
                    candidate_city=rec.get("city", ""),
                    candidate_province=rec.get("province", ""),
                ),
            ),
            reverse=True,
        )
        return matches, None


def _resolve_dki_city(found_city: str, found_province: str, subdivision: str, freeform: str) -> str:
    """Map Jakarta kecamatan to its specific DKI administrative city only when inside DKI Jakarta."""
    clean_prov = _clean_admin_text(found_province)
    clean_city = _clean_admin_text(found_city)
    in_dki = clean_prov in _JABODETABEK_PROVINCES or clean_city in {"jakarta", "dki jakarta", "dk jakarta"}
    if not in_dki or (clean_city and clean_city not in {"jakarta", "dki jakarta", "dk jakarta"}):
        return found_city
    for text in (subdivision, freeform):
        norm_text = normalize_text(text)
        if not norm_text:
            continue
        for pattern, admin_city in _DKI_DISTRICT_PATTERNS:
            if pattern.search(norm_text):
                return admin_city
    return found_city


def _is_subunit_candidate(query_name: str, candidate_name: str) -> bool:
    q_tokens = set(_TOKEN_RE.findall(normalize_text(query_name)))
    c_tokens = set(_TOKEN_RE.findall(normalize_text(candidate_name)))
    return bool((c_tokens & _SUBUNIT_TOKENS) - q_tokens)


_WEB_HEALTHCARE_RE = re.compile(
    r"\b(?:rumah sakit|klinik|puskesmas|hospital|hospitals|clinic|poliklinik|"
    r"kesehatan|kemkes|kemenkes|faskes|bpjs|dokter|medis|medical|igd|ugd|"
    r"rawat|persalinan|bersalin|rsud|rsup|rsupn|rsia|rsu|rs)\b",
    re.IGNORECASE,
)
_WEB_SPLIT_RE = re.compile(r"\s*(?:\||–|—|·|::| - | / |: )\s*")
_WEB_HANDLE_RE = re.compile(r"\s*\(@[^)]+\)\s*$")
_WEB_NON_FACILITY_TITLE_RE = re.compile(
    r"\b(?:lowongan|loker|karir|career|berita|artikel|wikipedia|youtube|tiktok|instagram|facebook|shopee|tokopedia)\b",
    re.IGNORECASE,
)

_INDONESIA_PROVINCES: tuple[tuple[str, str], ...] = (
    ("daerah khusus ibukota jakarta", "DKI Jakarta"),
    ("daerah khusus ibu kota jakarta", "DKI Jakarta"),
    ("dki jakarta", "DKI Jakarta"),
    ("dk jakarta", "DKI Jakarta"),
    ("daerah istimewa yogyakarta", "DI Yogyakarta"),
    ("di yogyakarta", "DI Yogyakarta"),
    ("jawa barat", "Jawa Barat"),
    ("jawa tengah", "Jawa Tengah"),
    ("jawa timur", "Jawa Timur"),
    ("banten", "Banten"),
    ("bali", "Bali"),
    ("sumatera utara", "Sumatera Utara"),
    ("sumatera selatan", "Sumatera Selatan"),
    ("sumatera barat", "Sumatera Barat"),
    ("riau", "Riau"),
    ("kepulauan riau", "Kepulauan Riau"),
    ("lampung", "Lampung"),
    ("jambi", "Jambi"),
    ("bengkulu", "Bengkulu"),
    ("aceh", "Aceh"),
    ("kepulauan bangka belitung", "Kepulauan Bangka Belitung"),
    ("kalimantan timur", "Kalimantan Timur"),
    ("kalimantan selatan", "Kalimantan Selatan"),
    ("kalimantan barat", "Kalimantan Barat"),
    ("kalimantan tengah", "Kalimantan Tengah"),
    ("kalimantan utara", "Kalimantan Utara"),
    ("sulawesi selatan", "Sulawesi Selatan"),
    ("sulawesi utara", "Sulawesi Utara"),
    ("sulawesi tengah", "Sulawesi Tengah"),
    ("sulawesi tenggara", "Sulawesi Tenggara"),
    ("gorontalo", "Gorontalo"),
    ("nusa tenggara barat", "Nusa Tenggara Barat"),
    ("nusa tenggara timur", "Nusa Tenggara Timur"),
    ("maluku", "Maluku"),
    ("maluku utara", "Maluku Utara"),
    ("papua", "Papua"),
)

_INDONESIA_CITIES: tuple[tuple[str, str, str], ...] = (
    ("jakarta pusat", "Jakarta Pusat", "DKI Jakarta"),
    ("jakarta utara", "Jakarta Utara", "DKI Jakarta"),
    ("jakarta barat", "Jakarta Barat", "DKI Jakarta"),
    ("jakarta selatan", "Jakarta Selatan", "DKI Jakarta"),
    ("jakarta timur", "Jakarta Timur", "DKI Jakarta"),
    ("kepulauan seribu", "Kepulauan Seribu", "DKI Jakarta"),
    ("tangerang selatan", "Tangerang Selatan", "Banten"),
    ("kabupaten tangerang", "Kabupaten Tangerang", "Banten"),
    ("kota tangerang", "Kota Tangerang", "Banten"),
    ("tangerang", "Kota Tangerang", "Banten"),
    ("kabupaten bekasi", "Kabupaten Bekasi", "Jawa Barat"),
    ("kota bekasi", "Kota Bekasi", "Jawa Barat"),
    ("bekasi", "Kota Bekasi", "Jawa Barat"),
    ("kabupaten bogor", "Kabupaten Bogor", "Jawa Barat"),
    ("kota bogor", "Kota Bogor", "Jawa Barat"),
    ("bogor", "Kota Bogor", "Jawa Barat"),
    ("depok", "Depok", "Jawa Barat"),
    ("bandung barat", "Bandung Barat", "Jawa Barat"),
    ("kabupaten bandung", "Kabupaten Bandung", "Jawa Barat"),
    ("kota bandung", "Bandung", "Jawa Barat"),
    ("bandung", "Bandung", "Jawa Barat"),
    ("cimahi", "Cimahi", "Jawa Barat"),
    ("surabaya", "Surabaya", "Jawa Timur"),
    ("kabupaten semarang", "Kabupaten Semarang", "Jawa Tengah"),
    ("kota semarang", "Semarang", "Jawa Tengah"),
    ("semarang", "Semarang", "Jawa Tengah"),
    ("yogyakarta", "Yogyakarta", "DI Yogyakarta"),
    ("sleman", "Sleman", "DI Yogyakarta"),
    ("bantul", "Bantul", "DI Yogyakarta"),
    ("medan", "Medan", "Sumatera Utara"),
    ("deli serdang", "Deli Serdang", "Sumatera Utara"),
    ("makassar", "Makassar", "Sulawesi Selatan"),
    ("denpasar", "Denpasar", "Bali"),
    ("badung", "Badung", "Bali"),
    ("gianyar", "Gianyar", "Bali"),
    ("palembang", "Palembang", "Sumatera Selatan"),
    ("kabupaten malang", "Kabupaten Malang", "Jawa Timur"),
    ("kota malang", "Malang", "Jawa Timur"),
    ("malang", "Malang", "Jawa Timur"),
    ("sidoarjo", "Sidoarjo", "Jawa Timur"),
    ("gresik", "Gresik", "Jawa Timur"),
    ("pekanbaru", "Pekanbaru", "Riau"),
    ("balikpapan", "Balikpapan", "Kalimantan Timur"),
    ("samarinda", "Samarinda", "Kalimantan Timur"),
    ("banjarmasin", "Banjarmasin", "Kalimantan Selatan"),
    ("pontianak", "Pontianak", "Kalimantan Barat"),
    ("manado", "Manado", "Sulawesi Utara"),
    ("padang", "Padang", "Sumatera Barat"),
    ("bandar lampung", "Bandar Lampung", "Lampung"),
    ("kota metro", "Metro", "Lampung"),
    ("surakarta", "Surakarta", "Jawa Tengah"),
    ("solo", "Surakarta", "Jawa Tengah"),
    ("cirebon", "Cirebon", "Jawa Barat"),
    ("karawang", "Karawang", "Jawa Barat"),
    ("purwakarta", "Purwakarta", "Jawa Barat"),
    ("kabupaten serang", "Kabupaten Serang", "Banten"),
    ("kota serang", "Serang", "Banten"),
    ("cilegon", "Cilegon", "Banten"),
    ("sukabumi", "Sukabumi", "Jawa Barat"),
    ("tasikmalaya", "Tasikmalaya", "Jawa Barat"),
    ("garut", "Garut", "Jawa Barat"),
    ("kediri", "Kediri", "Jawa Timur"),
    ("jember", "Jember", "Jawa Timur"),
    ("banyuwangi", "Banyuwangi", "Jawa Timur"),
    ("kota batu", "Batu", "Jawa Timur"),
    ("mataram", "Mataram", "Nusa Tenggara Barat"),
    ("kupang", "Kupang", "Nusa Tenggara Timur"),
    ("jayapura", "Jayapura", "Papua"),
    ("ambon", "Ambon", "Maluku"),
    ("batam", "Batam", "Kepulauan Riau"),
    ("tanjungpinang", "Tanjungpinang", "Kepulauan Riau"),
    ("jambi", "Jambi", "Jambi"),
    ("bengkulu", "Bengkulu", "Bengkulu"),
    ("banda aceh", "Banda Aceh", "Aceh"),
    ("kendari", "Kendari", "Sulawesi Tenggara"),
    ("gorontalo", "Gorontalo", "Gorontalo"),
    ("ternate", "Ternate", "Maluku Utara"),
    ("magelang", "Magelang", "Jawa Tengah"),
    ("salatiga", "Salatiga", "Jawa Tengah"),
    ("pekalongan", "Pekalongan", "Jawa Tengah"),
    ("tegal", "Tegal", "Jawa Tengah"),
    ("purwokerto", "Purwokerto", "Jawa Tengah"),
    ("klaten", "Klaten", "Jawa Tengah"),
    ("mojokerto", "Mojokerto", "Jawa Timur"),
    ("pasuruan", "Pasuruan", "Jawa Timur"),
    ("probolinggo", "Probolinggo", "Jawa Timur"),
    ("blitar", "Blitar", "Jawa Timur"),
    ("madiun", "Madiun", "Jawa Timur"),
    ("pangkalpinang", "Pangkalpinang", "Kepulauan Bangka Belitung"),
    ("palangkaraya", "Palangkaraya", "Kalimantan Tengah"),
    ("tarakan", "Tarakan", "Kalimantan Utara"),
    ("jakarta", "Jakarta", "DKI Jakarta"),
)
_PROVINCE_PATTERNS = tuple(
    (re.compile(r"\b" + re.escape(key) + r"\b"), prov)
    for key, prov in sorted(_INDONESIA_PROVINCES, key=lambda item: len(item[0]), reverse=True)
)
_CITY_PATTERNS = tuple(
    (re.compile(r"\b" + re.escape(key) + r"\b"), city, prov)
    for key, city, prov in sorted(_INDONESIA_CITIES, key=lambda item: len(item[0]), reverse=True)
)


def _extract_indonesia_location_from_text(text: str) -> tuple[str, str]:
    """Extract Indonesian city and province mentioned in web search text without trusting the query city."""
    norm = normalize_location(text)
    if not norm:
        return "", ""
    found_province = ""
    for pattern, province in _PROVINCE_PATTERNS:
        if pattern.search(norm):
            found_province = province
            break
    found_city = ""
    for pattern, city, city_province in _CITY_PATTERNS:
        if pattern.search(norm):
            found_city = city
            if not found_province:
                found_province = city_province
            break
    resolved_city = _resolve_dki_city(found_city, found_province, "", text)
    if resolved_city:
        found_city = resolved_city
    if found_city in {"Jakarta Pusat", "Jakarta Utara", "Jakarta Barat", "Jakarta Selatan", "Jakarta Timur", "Kepulauan Seribu"} and not found_province:
        found_province = "DKI Jakarta"
    return found_city, found_province


def _web_candidate_segments(title: str, snippet: str, query_name: str) -> list[str]:
    clean_title = _WEB_HANDLE_RE.sub("", (title or "").strip()).strip(" .,-|·")
    segments: list[str] = []
    if clean_title:
        segments.append(clean_title)
        for part in _WEB_SPLIT_RE.split(clean_title):
            part_clean = part.strip(" .,-|·")
            if part_clean and part_clean not in segments:
                segments.append(part_clean)
        if "," in clean_title:
            head = clean_title.split(",", 1)[0].strip(" .,-|·")
            if head and head not in segments:
                segments.append(head)
    if not segments or max(facility_similarity(query_name, seg) for seg in segments) < 0.84:
        clean_snippet = (snippet or "").strip()
        if clean_snippet:
            first_clause = re.split(r"(?:\.\s+|\s*\|\s*|\s+-\s+)", clean_snippet, maxsplit=1)[0].strip(" .,-|·")
            if first_clause and len(first_clause) <= 100 and first_clause not in segments:
                segments.append(first_clause)
    return segments


_DOCTOR_SPECIALTY_RE = re.compile(
    r"\b(?:sub)?sp\.?\s*[a-z]{1,6}(?:[\s./-]+[a-z]{1,6})*(?:\s*\([a-z]+\))?",
    re.IGNORECASE,
)
_DOCTOR_TITLE_TOKENS = frozenset({
    "dr", "drg", "prof", "dokter", "doctor", "drs", "dra", "ir",
    "h", "hj", "kh", "k",
    "mm", "mmb", "mars", "mkes", "mked", "mmed", "mph", "msc", "mbiomed", "mh", "mhkes", "phd",
    "sked", "skg", "skm", "aifo", "fiha", "finasim", "facp", "facg", "fascc", "fica", "fics", "fina",
    "sp", "spog", "sppd", "spjp", "spbm", "spko", "spa", "spb", "spm", "spp", "sptht", "spkk",
    "spdv", "spn", "sps", "spkj", "span", "sprad", "sppk", "sppa", "spot", "spu", "spbs",
    "spbtkv", "spbp", "spmk", "spok", "spgk", "spfm", "spkp", "spkl", "spak",
    "subsp", "kes", "ked", "med", "sc", "biomed", "kgeh", "kl",
})
_STRONG_MEDICAL_CONTEXT_RE = re.compile(
    r"\b(?:dokter|doctor|drg|spesialis|subspesialis|sp\.?[a-z]{1,6}|"
    r"kedokteran|faculty\s+of\s+medicine|rumah\s+sakit|rsud|rsup|rsupn|rsia|"
    r"klinik|puskesmas|hospital|hospitals|clinic|poliklinik|poli|"
    r"jadwal\s+prakt[ie]k|buat\s+janji|konsultasi|pasien|"
    r"alodokter|halodoc|okadoc|klikdokter|sehatq|kardiologi|gastroenterologi|"
    r"penyakit\s+dalam|bedah|obstetri|ginekologi)\b",
    re.IGNORECASE,
)
_NON_MEDICAL_DOCTORATE_RE = re.compile(
    r"\b(?:s\.?h\.?|m\.?h\.?|s\.?e\.?|m\.?si\.?|s\.?pd\.?|m\.?pd\.?|"
    r"s\.?kom\.?|m\.?kom\.?|s\.?t\.?|m\.?t\.?|lektor|dosen|"
    r"fakultas\s+hukum|fakultas\s+ekonomi|ilmu\s+hukum|prodi\s+s1)\b",
    re.IGNORECASE,
)
_LOWERCASE_MD_TITLE_RE = re.compile(r"\bdr\.?\s+[A-Za-z]")
_DOCTOR_FACILITY_NOISE_RE = re.compile(
    r"\b(?:pratama|utama|rawat\s+inap|24\s*jam|kota\s+adm(?:inistrasi)?|adm(?:inistrasi)?)\b",
    re.IGNORECASE,
)
_PUSKESMAS_DISTRICT_PREFIX = re.compile(r"^puskesmas\s+(?:kec\.?|kecamatan)\s+", re.I)
_FACILITY_TYPE_MARKERS = frozenset({
    "rumah", "sakit", "klinik", "puskesmas", "hospital", "hospitals", "clinic",
    "rs", "rsu", "rsud", "rsup", "rsupn", "rsia", "rsb", "rsj", "rsk",
})
_GENERIC_SINGLE_FACILITY_TOKENS = frozenset({
    "minggu", "senin", "selasa", "rabu", "kamis", "jumat", "sabtu",
    "sehat", "medis", "utama", "pratama", "jaya", "baru", "indah",
    "harapan", "bunda", "kasih", "mitra", "sentosa", "mulia",
})
_FACILITY_KNOWN_ALIASES: dict[str, tuple[str, ...]] = {
    "rscm": ("cipto", "mangunkusumo"),
    "rspad": ("gatot", "soebroto"),
    "rspi": ("pondok", "indah"),
    "rsab": ("harapan", "kita"),
}
_NON_FACILITY_CONFLICT_TOKENS = frozenset({"apotek", "farmasi", "toko", "warung"})
_TITLE_SEPARATOR_TOKENS = frozenset({"dr", "drg", "dokter", "prof"})
_PRACTICE_CONTEXT_RE = re.compile(r"\b(?:praktik|praktek|jadwal|practice|practices|dokter\s+di)\b", re.I)
_FORMER_PRACTICE_RE = re.compile(r"\b(?:pernah|sebelumnya|mantan|tidak lagi|pindah|formerly|previously)\b", re.I)


def _normalize_plain_text(text: str) -> str:
    """Lowercase and normalize non-alphanumeric characters without expanding facility abbreviations."""
    return re.sub(r"[^a-z0-9]+", " ", (text or "").casefold()).strip()


def extract_doctor_core_tokens(doctor_name: str | None) -> list[str]:
    """Strip medical titles/specialties and return meaningful core name tokens (>=2 letters)."""
    if not isinstance(doctor_name, str) or not doctor_name.strip():
        return []
    stripped = _DOCTOR_SPECIALTY_RE.sub(" ", doctor_name)
    tokens = re.findall(r"[a-z]+", stripped.casefold())
    return [tok for tok in tokens if len(tok) >= 2 and tok not in _DOCTOR_TITLE_TOKENS]


def is_sufficient_doctor_name(doctor_name: str | None) -> bool:
    """Return True when the doctor's core name has at least 2 full name tokens for safe matching."""
    return len(extract_doctor_core_tokens(doctor_name)) >= 2


def _one_letter_edit(expected: str, observed: str, *, minimum_length: int = 6) -> bool:
    """Allow one insertion, deletion, substitution, or swap of adjacent letters."""
    if (min(len(expected), len(observed)) < minimum_length or abs(len(expected) - len(observed)) > 1
            or not expected.isalpha() or not observed.isalpha()):
        return False
    if len(expected) > len(observed):
        expected, observed = observed, expected
    mismatch = next((i for i, (left, right) in enumerate(zip(expected, observed)) if left != right), len(expected))
    if len(expected) != len(observed):
        return expected[mismatch:] == observed[mismatch + 1:]
    if mismatch == len(expected):
        return False
    return (expected[mismatch + 1:] == observed[mismatch + 1:]
            or (expected[mismatch:mismatch + 2] == observed[mismatch:mismatch + 2][::-1]
                and expected[mismatch + 2:] == observed[mismatch + 2:]))


def _one_spelling_variation_matches(tokens: list[str], text_tokens: list[str], *, minimum_length: int = 6) -> bool:
    for start in range(len(text_tokens) - len(tokens) + 1):
        candidate = text_tokens[start:start + len(tokens)]
        differences = [(left, right) for left, right in zip(tokens, candidate) if left != right]
        if len(differences) == 1 and _one_letter_edit(*differences[0], minimum_length=minimum_length):
            return True
    return False


def _doctor_name_matches_text(doc_tokens: list[str], text: str, *, allow_spelling_variation: bool = True) -> bool:
    """Check that doctor core tokens appear in order within a tight proximity window."""
    if len(doc_tokens) < 2:
        return False
    text_tokens = _normalize_plain_text(text).split()
    if len(text_tokens) < 2:
        return False
    if allow_spelling_variation and _one_spelling_variation_matches(doc_tokens, text_tokens):
        return True

    if len(doc_tokens) == 2:
        t0, t1 = doc_tokens
        for idx, tok in enumerate(text_tokens):
            if tok != t0:
                continue
            if idx + 1 < len(text_tokens) and text_tokens[idx + 1] == t1:
                return True
            if (
                idx + 2 < len(text_tokens)
                and text_tokens[idx + 2] == t1
                and text_tokens[idx + 1] not in _TITLE_SEPARATOR_TOKENS
            ):
                return True
        return False

    max_window = len(doc_tokens) + 2
    first_token = doc_tokens[0]
    for start in range(len(text_tokens)):
        if text_tokens[start] != first_token:
            continue
        window = text_tokens[start:start + max_window]
        cursor = 0
        matched_full = 0
        matched_initial = 0
        all_aligned = True
        for d_idx, target in enumerate(doc_tokens):
            found_at = -1
            search_limit = min(len(window), cursor + 3)
            for pos in range(cursor, search_limit):
                cand = window[pos]
                if cand == target:
                    found_at = pos
                    matched_full += 1
                    break
                if d_idx > 0 and len(cand) == 1 and cand == target[0]:
                    found_at = pos
                    matched_initial += 1
                    break
            if found_at < 0 or (found_at > cursor and any(t in _TITLE_SEPARATOR_TOKENS for t in window[cursor:found_at])):
                all_aligned = False
                break
            cursor = found_at + 1
        if all_aligned and matched_full >= 2 and (matched_full + matched_initial) == len(doc_tokens):
            return True
    return False


def _has_medical_doctor_context(text: str) -> bool:
    """Return True if the search result item has medical/doctor context without confusing non-medical PhDs."""
    raw = text or ""
    if _STRONG_MEDICAL_CONTEXT_RE.search(raw):
        return True
    if _NON_MEDICAL_DOCTORATE_RE.search(raw):
        return False
    return bool(_LOWERCASE_MD_TITLE_RE.search(raw))


_CITY_ADMIN_PREFIX_RE = re.compile(
    r"\b(?:kota\s+adm(?:inistrasi)?\.?|kabupaten|kab\.?|kota|provinsi|prov\.?)\b",
    re.IGNORECASE,
)


def _compact_city_query(city: str | None) -> str:
    """Strip administrative prefixes such as 'Kota' or 'Kabupaten' from city names for web queries."""
    raw = (city or "").strip()
    if not raw:
        return ""
    stripped = re.sub(r"\s+", " ", _CITY_ADMIN_PREFIX_RE.sub(" ", raw)).strip(" ,.-")
    return _sanitize_search_query(stripped or raw)


def _compact_facility_query_for_doctor(facility_name: str, city: str | None = None) -> str:
    """Drop overly specific tier/admin qualifiers from the doctor query while preserving the facility name."""
    cleaned = re.sub(r"\s+", " ", _DOCTOR_FACILITY_NOISE_RE.sub(" ", facility_name or "")).strip(" ,.-")
    cleaned = _PUSKESMAS_DISTRICT_PREFIX.sub("Puskesmas ", cleaned)
    target = cleaned if core_tokens(cleaned, _FACILITY_STOPWORDS) else (facility_name or "").strip()
    locality = _compact_city_query(city)
    if locality and _tokens_appear_in_window(normalize_location(locality).split(), normalize_location(target).split(), max_gap=0):
        locality = ""
    return _sanitize_search_query(target, locality)


def _facility_variants(name: str, city: str | None = None) -> list[list[str]]:
    normalized_name = _PUSKESMAS_DISTRICT_PREFIX.sub("puskesmas ", normalize_text(name))
    tokens = core_tokens(normalized_name, _FACILITY_STOPWORDS)
    variants = [tokens] if tokens else []
    city_tokens = core_tokens(normalize_location(city or ""), _CITY_STOPWORDS)
    if city_tokens and len(tokens) > len(city_tokens) and tokens[-len(city_tokens):] == city_tokens:
        variants.append(tokens[:-len(city_tokens)])
    for alias, expanded in _FACILITY_KNOWN_ALIASES.items():
        if tokens == [alias]:
            variants.append(list(expanded))
        elif tokens == list(expanded):
            variants.append([alias])
    return variants


def _equivalent_facility_aliases(facility: str, city: str | None, aliases) -> tuple[str, ...]:
    """Only exact registered name variants establish an alias equivalence.

    A parent brand can select a search domain, but cannot erase a branch name.
    """
    query_variants = _facility_variants(facility, city)
    if any(q == v for alias in aliases for v in _facility_variants(alias, city) for q in query_variants):
        return tuple(aliases)
    return ()


def _doctor_facility_match(facility: str, text: str, *, city: str | None = None, aliases=(), allow_spelling_variation=False) -> bool:
    normalized_facility, normalized_text = normalize_text(facility), normalize_text(text)
    kinds = {"clinic": r"\b(?:klinik|clinic)\b", "hospital": r"\b(?:rumah sakit|hospitals?)\b", "puskesmas": r"\bpuskesmas\b"}
    requested = {kind for kind, pattern in kinds.items() if re.search(pattern, normalized_facility)}
    observed = {kind for kind, pattern in kinds.items() if re.search(pattern, normalized_text)}
    if requested and observed and requested.isdisjoint(observed):
        return False
    variants = _facility_variants(facility, city)
    for alias in aliases:
        variants.extend(_facility_variants(alias, city))
    text_tokens = normalized_text.split()
    for variant in variants:
        generic_name = (allow_spelling_variation and len(requested) == 1 and len(variant) == 1
                        and variant[0] in _GENERIC_SINGLE_FACILITY_TOKENS)
        if not generic_name and _tokens_appear_in_window(variant, text_tokens, max_gap=2):
            return True
        if not allow_spelling_variation:
            continue
        if len(variant) > 1 and _one_spelling_variation_matches(variant, text_tokens):
            return True
        if len(variant) == 1 and len(requested) == 1 and requested <= observed:
            kind = kinds[next(iter(requested))]
            for match in re.finditer(kind + r"(?:\s+(?:pratama|utama))?\s+([a-z0-9]+)", normalized_text):
                if variant[0] == match[1] or _one_letter_edit(variant[0], match[1], minimum_length=5):
                    return True
    return False


def _doctor_location(city: str | None, text: str) -> str:
    if not city:
        return "unknown"
    found_city, province = _extract_indonesia_location_from_text(text)
    if found_city:
        return "matched" if location_matches(city, found_city, province, text) else "conflict"
    tokens = set(core_tokens(normalize_location(city), _CITY_STOPWORDS))
    return "matched" if tokens and tokens <= set(normalize_location(text).split()) else "unknown"


def _official_doctor_domains(facility: str, registry: dict) -> list[str]:
    return [domain for domain, aliases in registry.items()
            if any(_doctor_facility_match(alias, facility) or _doctor_facility_match(facility, alias)
                   for alias in aliases)]


def _branch_roster_matches(domain, facility, city):
    if domain not in BRANCH_ROSTERS:
        return True
    name, expected_city, _ = BRANCH_ROSTERS[domain]
    cleaned = _PUSKESMAS_DISTRICT_PREFIX.sub("puskesmas ", normalize_text(facility))
    return cleaned == normalize_text(name) and normalize_location(city or "") == normalize_location(expected_city)


def _facility_authority_websites(page: dict, facility: str, city: str) -> dict[str, str]:
    if page.get("status") != "read" or not is_facility_authority_profile(page.get("url")):
        return {}
    names = [page.get("title", ""), *page.get("headings", [])]
    if not any(_doctor_facility_match(facility, name, city=city) for name in names):
        return {}
    context = " ".join([*names, page.get("text", "")[:3500]])
    if _doctor_location(city, context) != "matched":
        return {}
    return facility_website_urls(page)


def _dedicated_puskesmas_host(url: str | None, facility: str, city: str | None) -> str | None:
    if not normalize_text(facility).startswith("puskesmas "):
        return None
    government = government_doctor_domain(url) or ""
    label = government.removeprefix("www.").split(".")[0].replace("-", "")
    return government if any(label == "puskesmas" + "".join(tokens)
                             for tokens in _facility_variants(facility, city)) else None


def _lisa_domain(item: dict) -> str:
    value = item.get("domain")
    return value.lower() if isinstance(value, str) and re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", value, re.I) else ""


def _roster_identity(item: dict, facility: str, city: str | None, aliases) -> str | None:
    title = str(item.get("page_title") or "")
    if not _doctor_facility_match(facility, title, city=city, aliases=aliases):
        return None

    # A dedicated government site can bind a roster to the one address in its
    # contact section, even when its schedule rows contain no address column.
    url = source_url(item.get("url"))
    if _dedicated_puskesmas_host(url, facility, city):
        addresses = {normalize_location(address): address for address in item.get("contact_addresses", [])}
        return next(iter(addresses.values()), title) if len(addresses) <= 1 else None

    # Network brands alone (e.g. Siloam) cannot attribute a roster to a branch.
    specific_entity = any(len(core_tokens(a, _FACILITY_STOPWORDS)) >= 2
                          or normalize_text(a) in _FACILITY_KNOWN_ALIASES for a in aliases)
    if not specific_entity:
        return None
    contexts = [block for block in item.get("identity_blocks", [])
                if _doctor_facility_match(facility, block, city=city, aliases=aliases)
                and _doctor_location(city, block) != "unknown"]
    contexts.sort(key=lambda block: _doctor_location(city, block) == "matched", reverse=True)
    if contexts:
        return contexts[0][:1000]
    return title[:1000] if not government_doctor_domain(url) else None


def _doctor_roster_entry(item: dict, doc_tokens: list[str], facility: str, city: str | None, aliases) -> dict | None:
    identity = _roster_identity(item, facility, city, aliases)
    entries = []
    for table in item.get("tables", []):
        headers = [normalize_text(str(h)) for h in table.get("headers", [])]
        doctor_index = next((i for i, h in enumerate(headers) if re.search(r"\b(?:dokter|doctor|physician)\b", h)), None)
        if doctor_index is None:
            continue
        facility_index = next((i for i, h in enumerate(headers) if re.search(r"rumah sakit|faskes|hospital|facility|tempat praktik|tempat praktek|lokasi|cabang", h)), None)
        city_index = next((i for i, h in enumerate(headers) if re.search(r"\b(?:kota|city|kabupaten|alamat)\b", h)), None)
        for cells in table.get("rows", []):
            if doctor_index >= len(cells) or not _doctor_name_matches_text(doc_tokens, cells[doctor_index]):
                continue
            quote = "; ".join(f"{table['headers'][i]}: {cell}" if i < len(headers) else cell for i, cell in enumerate(cells))
            entries.append({"text": quote, "doctor_text": cells[doctor_index], "structure": "schedule_row",
                            "facility_text": cells[facility_index] if facility_index is not None and facility_index < len(cells) else None,
                            "city_text": cells[city_index] if city_index is not None and city_index < len(cells) else None})
    for card in item.get("cards", []):
        if _doctor_name_matches_text(doc_tokens, card):
            entries.append({"text": card, "doctor_text": card, "structure": "doctor_card", "facility_text": None, "city_text": None})
    # Some dedicated schedules list individual doctors as headings inside one
    # large article. Never attribute the entire article to one doctor.
    parsed = urlsplit(item.get("url") or "")
    branch = BRANCH_ROSTERS.get(parsed.hostname)
    if (branch and aliases and identity and parsed.path == branch[2] and not parsed.query
            and _branch_roster_matches(parsed.hostname, facility, city)):
        in_roster = False
        for heading in item.get("headings", []):
            if re.fullmatch(r"(?:daftar |jadwal )?dokter(?: umum)?(?: (?:dan|&) dokter gigi)?", heading, re.I):
                in_roster = True
            elif not re.match(r"^drg?\.?\s+", heading, re.I):
                in_roster = False
            elif in_roster and extract_doctor_core_tokens(heading) == doc_tokens:
                entries.append({"text": heading, "doctor_text": heading, "structure": "doctor_heading",
                                "facility_text": None, "city_text": None})
    evaluated = []
    for entry in entries:
        quote = entry["text"]
        location = _doctor_location(city, entry["city_text"] if entry["city_text"] is not None else quote)
        result = {"text": quote, "facility_hit": False, "location": location,
                  "location_source": "doctor_entry", "facility_context": identity, "structure": entry["structure"],
                  "exact_name": _doctor_name_matches_text(doc_tokens, entry["doctor_text"], allow_spelling_variation=False)}
        evaluated.append(result)
        if not _has_medical_doctor_context(quote):
            continue
        if _FORMER_PRACTICE_RE.search(quote):
            continue
        name_chunks = re.split(r"\bdr(?:g)?\.?\s+", entry["doctor_text"], flags=re.I)[1:]
        if any(len(extract_doctor_core_tokens(chunk)) >= 2 and not _doctor_name_matches_text(doc_tokens, chunk) for chunk in name_chunks):
            continue
        own_facility = entry["facility_text"]
        # An explicitly different facility in a row/card overrides site context.
        names_facility = bool(re.search(r"\b(?:rumah sakit|rs\w*|klinik|puskesmas|hospital|clinic)\b", normalize_text(quote)))
        facility_text = own_facility if own_facility is not None else quote
        facility_hit = _doctor_facility_match(facility, facility_text, city=city, aliases=aliases, allow_spelling_variation=True)
        puskesmas = normalize_text(facility).startswith("puskesmas ")
        if own_facility is not None and puskesmas:
            facility_hit = facility_hit and any(
                expected == observed or (len(expected) == len(observed)
                    and _one_spelling_variation_matches(expected, observed, minimum_length=5))
                for expected in _facility_variants(facility, city)
                for observed in _facility_variants(own_facility, city)
            )
        if not facility_hit and (own_facility is not None or names_facility):
            continue
        if not facility_hit and not identity:
            continue
        # A direction or explicit branch suffix can identify a different puskesmas.
        if puskesmas and own_facility is None and any(
            re.search(rf"\bpuskesmas {' '.join(variant)} (?:barat|timur|utara|selatan|pusat|cabang|pembantu)\b",
                      normalize_text(quote))
            for variant in _facility_variants(facility, city)[:1]
        ):
            continue
        result["facility_hit"] = True
        if location == "unknown" and entry["city_text"] is None and identity:
            result["location"], result["location_source"] = _doctor_location(city, identity), "official_page_identity"
    # A rejected structured entry cannot be upgraded by flattening adjacent rows.
    evaluated.sort(key=lambda r: (r["facility_hit"] and r["location"] != "conflict", r["exact_name"],
                                  r["facility_hit"], r["location"] == "matched"), reverse=True)
    return evaluated[0] if evaluated else None


def _doctor_record(item: dict, doc_tokens: list[str], doctor: str, facility: str,
                   city: str | None, checked_at: str, *, page: bool = False, aliases=()) -> dict | None:
    title = str(item.get("title") or "").strip()
    text = str(item.get("snippet") or "").strip()
    combined = f"{title} {text}".strip()
    if not (_doctor_name_matches_text(doc_tokens, combined) and _has_medical_doctor_context(combined)):
        return None
    facility_hit = _doctor_facility_match(facility, combined, city=city, aliases=aliases, allow_spelling_variation=True)
    location = _doctor_location(city, combined)
    roster = _doctor_roster_entry(item, doc_tokens, facility, city, aliases) if page else None
    structure, location_source, facility_context = "profile_context", "doctor_entry", None
    if roster is not None:
        text, facility_hit, location = roster["text"], roster["facility_hit"], roster["location"]
        structure, location_source, facility_context = roster["structure"], roster["location_source"], roster["facility_context"]
    # A shared site footer or a large directory is not an individual affiliation.
    if page and roster is None:
        facility_hit = False
        blocks = text.splitlines()
        if not any(_doctor_name_matches_text(doc_tokens, block) for block in blocks):
            return None  # A JavaScript shell/search title is not page evidence.
        for index, block in enumerate(blocks):
            if not _doctor_name_matches_text(doc_tokens, block):
                continue
            context_blocks = blocks[max(0, index-1):index+13]
            context = " ".join(context_blocks)[:1400]
            relation = bool(re.search(r"\b(?:praktik|praktek|jadwal|practice|practices|dokter\s+(?:di|spesialis)|lokasi|rumah sakit|hospital)\b", context, re.I))
            historical = bool(_FORMER_PRACTICE_RE.search(context))
            multiple_doctors = len(re.findall(r"\bdr(?:g)?\.?\s+[A-Z]", context)) > 1
            other_doctor = any(re.search(r"\bdr(?:g)?\.?\s+[A-Z][a-z]", b) and not _doctor_name_matches_text(doc_tokens, b) for b in context_blocks)
            if (relation and not historical and not multiple_doctors and not other_doctor
                    and _doctor_facility_match(facility, context, city=city, aliases=aliases, allow_spelling_variation=True)):
                facility_hit = True
                text = context
                location = _doctor_location(city, context)
                break
        if facility_hit and location == "unknown":
            identity = _roster_identity(item, facility, city, aliases)
            if identity:
                location = _doctor_location(city, identity)
                location_source = "official_page_identity"
                facility_context = identity
    published = str(item.get("published") or "")[:10]
    try:
        published_date = datetime.strptime(published, "%Y-%m-%d").date()
        age = (datetime.now(timezone.utc).date() - published_date).days
        stale = age > 730 or age < -1
    except ValueError:
        published, stale = None, False
    def specialties(value):
        return set(re.findall(r"\bsp\s*[.]?\s*([a-z]{1,5})\b", value.casefold()))
    requested_specialties, observed_specialties = specialties(doctor), specialties(f"{title} {text}")
    specialty = "conflict" if requested_specialties and observed_specialties and requested_specialties.isdisjoint(observed_specialties) else ("matched" if requested_specialties and observed_specialties else "unknown")
    linked = facility_hit and location != "conflict" and specialty != "conflict"
    path = urlsplit(source_url(item.get("url")) or "").path
    page_heading = str(item.get("page_title") or title) + " " + " ".join(item.get("headings", []))
    profile_page = bool(re.search(r"dokter|doctor|physician|jadwal|schedule|profil", path + " " + page_heading, re.I))
    article_page = bool(re.search(r"berita|artikel|news|webinar|event", path + " " + page_heading, re.I))
    strong = page and linked and not stale and (profile_page or structure == "doctor_heading") and not article_page
    return {
        "doctor_name": doctor, "facility_name": facility,
        "matched_title": title[:180], "matched_snippet": text[:800],
        "source_url": source_url(item.get("url")), "source_domain": (urlsplit(source_url(item.get("url")) or "").hostname or ""),
        "facility_matched": facility_hit, "location_status": location,
        "specialty_status": specialty,
        "evidence_structure": structure if page else "search_snippet",
        "location_source": location_source, "facility_context": facility_context,
        "evidence_level": "official_page" if strong else ("official_page_limited" if page else "search_snippet"),
        "source_date": published, "source_stale": stale, "checked_at": checked_at,
        "page_status": "read" if page else "not_read", "source": "web_search_live",
        "status": "matched_at_facility" if strong else ("affiliation_indication" if linked else "doctor_found_unlinked"),
    }


def _schedule_file_record(page, tokens, doctor, facility, city, checked, aliases):
    """Never infer a confirmed practice from flattened PDF columns or OCR."""
    best = None
    for part in page["schedule_pages"]:
        lines = [line.strip() for line in part["text"].splitlines() if line.strip()]
        # Only a single unambiguous facility heading may provide context.
        headings = [s for s in lines if re.search(r"\b(?:rumah sakit|rs\w*|klinik|puskesmas|hospital|clinic)\b", s, re.I)]
        heading = headings[0] if len(headings) == 1 and headings[0] in lines[:4] else ""
        for line in lines:
            if not _doctor_name_matches_text(tokens, line, allow_spelling_variation=False):
                continue
            if not _has_medical_doctor_context(line) or len(re.findall(r"\bdrg?\b", line, re.I)) > 1:
                continue
            if _FORMER_PRACTICE_RE.search(line):
                continue
            item = {"url": page["url"], "title": heading, "snippet": line}
            record = _doctor_record(item, tokens, doctor, facility, city, checked, aliases=aliases)
            if record:
                record.update(evidence_level="official_page_limited", evidence_structure=part["method"],
                              source_page=part["number"], page_status="read", source_link_status="resolved")
                if record["status"] == "affiliation_indication":
                    return record
                best = record
    return best


def _tokens_appear_in_window(tokens: list[str], text_tokens: list[str], max_gap: int = 2) -> bool:
    if not tokens or len(text_tokens) < len(tokens):
        return False
    first = tokens[0]
    for start in range(len(text_tokens)):
        if text_tokens[start] != first:
            continue
        cursor = start + 1
        ok = True
        for target in tokens[1:]:
            limit = min(len(text_tokens), cursor + max_gap + 1)
            hit = next((pos for pos in range(cursor, limit) if text_tokens[pos] == target), -1)
            if hit < 0:
                ok = False
                break
            cursor = hit + 1
        if ok:
            return True
    return False


class WebSearchAdapter:
    """Privacy-preserving live facility lookup via internal web search service (lisa-camoufox)."""

    def __init__(
        self,
        base_url: str = "",
        *,
        timeout: float = 20.0,
        count: int = 5,
        lang: str = "id",
        scope: str = INDONESIA_SCOPE,
        official_sources: dict | None = None,
        page_reader=None,
        url_resolver=None,
        official_rosters: dict | None = None,
        references: PublicDirectory | None = None,
    ):
        self.official_sources = dict(DEFAULT_OFFICIAL_SOURCES if official_sources is None else official_sources)
        self.references = references
        self.page_reader = page_reader or read_public_page
        self.url_resolver = url_resolver or resolve_google_url
        self.official_rosters = dict(DEFAULT_OFFICIAL_ROSTERS if official_rosters is None else official_rosters)
        self.base_url = (base_url or "").strip().rstrip("/")
        self.timeout = max(1.0, float(timeout))
        self.count = max(1, min(20, int(count)))
        self.lang = (lang or "id").strip() or "id"
        self.scope = (scope or INDONESIA_SCOPE).strip().casefold()
        self._client_lock = threading.Lock()
        self._search_slot = threading.Lock()
        self._http_client: httpx.Client | None = None

    def _get_http_client(self) -> httpx.Client:
        with self._client_lock:
            if self._http_client is None:
                self._http_client = httpx.Client(
                    follow_redirects=False,
                    trust_env=False,
                    limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
                )
            return self._http_client

    def close(self) -> None:
        with self._client_lock:
            client = self._http_client
            self._http_client = None
        if client is not None:
            client.close()

    def is_configured(self) -> bool:
        return Settings.validate_url(self.base_url, "", require_key=False)

    def check_health(self) -> bool:
        if not self.is_configured():
            return False
        url = f"{self.base_url}/healthz"
        try:
            if getattr(httpx.Client, "__module__", "").startswith("httpx"):
                response = self._get_http_client().get(url, timeout=min(3.0, self.timeout))
            else:
                with httpx.Client(timeout=min(3.0, self.timeout), follow_redirects=False, trust_env=False) as client:
                    response = client.get(url)
            if not response.is_success:
                return False
            payload = response.json()
            return isinstance(payload, dict) and payload.get("status") == "ok"
        except Exception:
            return False

    def _queued_search(self, query, *, user_agent, budget, read_cap):
        """Charge queue time to the total budget, not the individual HTTP read cap."""
        start = time.monotonic()
        minimum = min(3.0, budget / 2)
        if not self._search_slot.acquire(timeout=max(0, budget - minimum)):
            return [], "queue_timeout", time.monotonic() - start, 0.0
        try:
            waited = time.monotonic() - start
            available = min(read_cap, budget - waited)
            if available < minimum:
                return [], "queue_timeout", waited, 0.0
            items, note = self._fetch_search_results(query, user_agent=user_agent, timeout=available)
            return items, note, waited, available
        finally:
            self._search_slot.release()

    def _fetch_search_results(self, query: str, *, user_agent: str, timeout: float | None = None) -> tuple[list[dict[str, Any]], str | None]:
        if not self.is_configured():
            return [], "not_configured"

        url = f"{self.base_url}/search"
        params = {"q": query, "count": self.count, "lang": self.lang}
        headers = {"User-Agent": user_agent}

        try:
            if getattr(httpx.Client, "__module__", "").startswith("httpx"):
                response = self._get_http_client().get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=min(self.timeout, timeout or self.timeout),
                )
            else:
                with httpx.Client(timeout=min(self.timeout, timeout or self.timeout), follow_redirects=False, trust_env=False) as client:
                    response = client.get(url, params=params, headers=headers)
            if response.status_code == 429:
                logger.warning("web_search_rate_limited status=429")
                return [], "quota_exceeded"
            if not response.is_success:
                logger.warning("web_search_upstream_error status=%d", response.status_code)
                return [], "upstream_error"
            try:
                payload = response.json()
            except ValueError:
                return [], "schema_error"
        except httpx.ReadTimeout:
            logger.warning("web_search_response_timeout")
            return [], "read_timeout"
        except Exception as exc:
            logger.warning("web_search_request_failed error_type=%s", type(exc).__name__)
            return [], "upstream_error"

        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            return [], "schema_error"

        if user_agent == "MedikaDoctorLookup/1.0" and payload["results"]:
            items = [item for item in payload["results"] if isinstance(item, dict)
                     and any(isinstance(item.get(k), str) and item[k].strip() for k in ("title", "snippet", "url"))
                     and all(item.get(k) is None or isinstance(item[k], str) for k in ("title", "snippet", "url"))]
            return (items, None) if items else ([], "schema_error")
        return [item for item in payload["results"] if isinstance(item, dict)], None

    def lookup(self, facility_name: str, city: str | None = None) -> tuple[list[dict[str, str]], str | None]:
        clean_name = (facility_name or "").strip()
        if not clean_name:
            return [], None

        # Send ONLY facility_name and city; never patient identity, diagnosis, or images.
        query = _sanitize_search_query(clean_name, city)
        items, note, _, _ = self._queued_search(query, user_agent="MedikaFacilityLookup/1.0",
                                               budget=self.timeout, read_cap=self.timeout)
        if note is not None or not items:
            return [], "upstream_error" if note in {"read_timeout", "queue_timeout"} else note

        q_nonloc = {
            tok for tok in core_tokens(clean_name, _FACILITY_STOPWORDS)
            if len(tok) >= 3 and tok not in _LOCATION_SUFFIX_TOKENS
        }
        matches: list[dict[str, str]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            snippet = str(item.get("snippet") or "").strip()
            if not title:
                continue
            combined_text = f"{title} {snippet}".strip()
            if not _WEB_HEALTHCARE_RE.search(normalize_text(combined_text)):
                continue

            found_city, found_province = _extract_indonesia_location_from_text(combined_text)
            if self.scope == JABODETABEK_SCOPE and not is_in_jabodetabek(found_city, found_province, snippet):
                continue

            best_name = ""
            best_sim = 0.0
            for segment in _web_candidate_segments(title, snippet, clean_name):
                if _WEB_NON_FACILITY_TITLE_RE.search(segment):
                    continue
                sim = facility_similarity(
                    clean_name,
                    segment,
                    candidate_address=snippet,
                    candidate_city=found_city,
                    candidate_province=found_province,
                )
                if sim > best_sim or (sim == best_sim and best_name and len(segment) < len(best_name)):
                    best_sim = sim
                    best_name = segment
            if not best_name or best_sim < 0.84:
                continue

            name_tokens = set(_TOKEN_RE.findall(best_name.casefold()))
            if name_tokens & GooglePlacesAdapter._EXCLUDED_NAME_TOKENS:
                continue

            if q_nonloc:
                addr_tokens = set(_TOKEN_RE.findall(normalize_location(f"{snippet} {found_city} {found_province}")))
                c_nonloc = {
                    tok for tok in core_tokens(best_name, _FACILITY_STOPWORDS)
                    if len(tok) >= 3 and tok not in _LOCATION_SUFFIX_TOKENS
                }
                missing = {tok for tok in (q_nonloc - c_nonloc) if tok not in addr_tokens}
                if len(missing) >= 2:
                    continue

            norm_best = normalize_text(best_name)
            if "puskesmas" in norm_best:
                facility_type = "Puskesmas"
            elif "klinik" in norm_best and "rumah sakit" not in norm_best:
                facility_type = "Klinik"
            else:
                facility_type = "RS"

            matches.append({
                "official_name": best_name,
                "facility_type": facility_type,
                "city": found_city,
                "province": found_province,
                "address": snippet[:280],
                "facility_code": "",
                "source": "web_search_live",
                "source_authority": "live_web_search",
            })

        matches.sort(
            key=lambda rec: (
                0 if _is_subunit_candidate(clean_name, rec["official_name"]) else 1,
                1 if rec["city"] else 0,
                facility_similarity(
                    clean_name,
                    rec["official_name"],
                    candidate_address=rec.get("address", ""),
                    candidate_city=rec.get("city", ""),
                    candidate_province=rec.get("province", ""),
                ),
            ),
            reverse=True,
        )
        return matches, None

    def lookup_doctor(
        self, doctor_name: str | None, facility_name: str | None, city: str | None = None,
        *, facility_hint: str | None = None,
    ) -> tuple[dict[str, Any], str | None]:
        clean_doctor, clean_facility = (doctor_name or "").strip(), (facility_name or "").strip()
        empty = {"matched_record": None, "candidate_count": 0, "evidence": []}
        if not clean_doctor or not clean_facility:
            return {**empty, "status": "unverified"}, None
        doc_tokens = extract_doctor_core_tokens(clean_doctor)
        if len(doc_tokens) < 2:
            return {**empty, "status": "insufficient_name"}, None
        if not self.is_configured():
            return {**empty, "status": "unverified"}, "not_configured"

        # Only doctor/facility/city leave this adapter; never patient data or images.
        prefix = "drg" if re.search(r"\bdrg\b", clean_doctor, re.I) else "dr"
        name_query = f"{prefix} {' '.join(doc_tokens)}"
        domains = [d for d in _official_doctor_domains(clean_facility, self.official_sources)
                   if _branch_roster_matches(d, clean_facility, city)]
        aliases_by_domain = {domain: _equivalent_facility_aliases(clean_facility, city, self.official_sources[domain]) for domain in domains}
        aliases = tuple(alias for variants in aliases_by_domain.values() for alias in variants)
        query_facility = min(aliases, key=len) if aliases else clean_facility
        facility_query = _compact_facility_query_for_doctor(query_facility, city)
        authority_query = f"site:{FACILITY_AUTHORITY_DOMAIN} {facility_query}"
        puskesmas = normalize_text(clean_facility).startswith("puskesmas ")
        clinic = normalize_text(clean_facility).startswith("klinik ")
        government_facility = bool(re.search(r"\b(?:puskesmas|pusk|rsud|rsup|rsupn)\b", clean_facility, re.I))
        authority_first = (not domains and city and not government_facility
                           and bool(re.search(r"\b(?:rumah sakit|hospitals?)\b", normalize_text(clean_facility))))
        queries = deque()
        if domains:
            queries.append((f"site:{domains[0]} {name_query}", "official_site"))
        elif authority_first:
            queries.append((authority_query, "facility_authority"))
        elif puskesmas:
            facility_name_query = _compact_facility_query_for_doctor(clean_facility)
            queries.append((f'site:go.id "{facility_name_query}" "jadwal dokter"', "facility_roster"))
        queries.append((f"{name_query} {_compact_facility_query_for_doctor(query_facility)}", "doctor_facility"))
        if not domains and (clinic or government_facility):
            queries.append((f"jadwal dokter {facility_query}", "facility_roster"))
        queries.append((f"{name_query} {_compact_city_query(city)}".strip(), "doctor_city"))
        attempts, evidence = [], []
        identity_candidate = None
        checked_at = datetime.now(timezone.utc).isoformat()
        # A map result can guide discovery, never supply an alias or authorize a domain.
        if facility_hint:
            locality = _compact_city_query(city)
            if _tokens_appear_in_window(normalize_text(locality).split(), normalize_text(facility_hint).split(), max_gap=0):
                locality = ""
            hint_query = f"{name_query} {_sanitize_search_query(facility_hint, locality)}"
            if any(hint_query.casefold() == q.casefold() for q, _ in queries):
                return {**empty, "status": "not_found"}, None
            queries = deque([(hint_query, "confirmed_facility")])
        deadline = time.monotonic() + (min(6.0, self.timeout) if facility_hint else self.timeout)
        index_key = PublicDirectory.key(normalize_text(clean_facility), (city or "").casefold().strip())
        if self.references and not facility_hint:
            for checked, item in self.references.pages(index_key):
                try:
                    url = source_url(item["url"])
                    registered = official_domain(url, domains)
                    if not registered and not government_doctor_domain(url):
                        continue
                    record = _doctor_record(item, doc_tokens, clean_doctor, clean_facility, city, checked,
                                            page=True, aliases=aliases_by_domain.get(registered, ()))
                except (ValueError, TypeError, KeyError, AttributeError, IndexError):
                    continue
                if record and record["status"] == "matched_at_facility":
                    record.update(source="public_directory", source_link_status="resolved")
                    return {"status": record["status"], "matched_record": record, "evidence": [record],
                            "checked_at": checked, "candidate_count": 1, "search_incomplete": False,
                            "attempts": [{"provider": "public_directory", "phase": "saved_page",
                                          "status": "completed", "candidate_count": 1}]}, None
        fetched: dict[str, dict] = {}
        resolved: dict[str, str | None] = {}
        pending_sources: dict[str, dict] = {}
        authority_pages: set[str] = set()
        authorities: dict[str, str] = {}
        authority_websites: dict[str, str] = {}
        authority_scheduled = bool(authority_first)
        authority_index_checked = False
        jakarta_index_checked = False
        seen_queries = set()
        count, last_error = 0, None
        lisa_timed_out = False
        ranks = {"matched_at_facility": 3, "affiliation_indication": 2, "doctor_found_unlinked": 1}

        def read_evidence_page(url: str, fallback_title="", fallback_date=None):
            nonlocal last_error
            host = urlsplit(url).hostname or ""
            registered = official_domain(url, domains)
            government = government_doctor_domain(url)
            authority = authorities.get(host.removeprefix("www."))
            approved = registered or government or (host if authority else None)
            if not approved:
                return {"status": "unverified_source"}, None
            if url not in fetched and len(fetched) < 3 and deadline-time.monotonic() > 0:
                try:
                    direct = registered and urlsplit(url).path in self.official_rosters.get(registered, ())
                    page_timeout = 6.0 if direct else 4.0
                    fetched[url] = self.page_reader(url, timeout=min(page_timeout, deadline-time.monotonic()),
                                                    allowed_domains=[approved])
                except Exception:
                    fetched[url] = {"status": "source_unavailable"}
            page = fetched.get(url, {"status": "source_budget_reached"})
            if page.get("status") != "read":
                if page.get("status") not in {"source_budget_reached", "source_too_large", "unsupported_content", "source_no_text"}:
                    last_error = "upstream_error"
                return page, None
            final_url = source_url(page.get("url"))
            final_host = urlsplit(final_url or "").hostname or ""
            if (not official_domain(final_url, [approved]) or (not registered and final_host != host)
                    or (government and not registered and not government_doctor_domain(final_url))):
                last_error = "schema_error"
                return {"status": "unsafe_source"}, None
            if page.get("schedule_pages"):
                return page, _schedule_file_record(page, doc_tokens, clean_doctor, clean_facility, city, checked_at,
                                                   aliases_by_domain.get(registered, ()))
            page_item = {"title": page.get("title") or fallback_title, "url": page["url"],
                         "snippet": page.get("text", ""), "published": page.get("published") or fallback_date,
                         "page_title": page.get("title", ""), "headings": page.get("headings", []),
                         "identity_blocks": page.get("identity_blocks", []),
                         "contact_addresses": page.get("contact_addresses", []),
                         "tables": page.get("tables", []), "cards": page.get("cards", [])}
            page_aliases = aliases_by_domain.get(registered, ()) if registered else (clean_facility,)
            record = _doctor_record(page_item, doc_tokens, clean_doctor, clean_facility, city, checked_at, page=True, aliases=page_aliases)
            if record:
                record["source_link_status"] = "resolved"
                if (self.references and record["status"] == "matched_at_facility"
                        and (registered or government) and not urlsplit(final_url).query):
                    # Persist only public page content, never a search-result title or document field.
                    self.references.save(index_key, checked_at, {**page_item, "url": final_url,
                                                                 "title": page_item["page_title"]})
                if authority:
                    record["source_authority_url"] = authority
                    record["discovery_method"] = "government_facility_referral"
                elif government and not registered:
                    record["discovery_method"] = "government_doctor_page"
            return page, record

        def verify_facility_website(url: str, *, via: str = "lisa") -> None:
            remaining = deadline - time.monotonic()
            if url in authority_pages or len(authority_pages) >= 2 or remaining <= 0 or not city:
                return
            authority_pages.add(url)
            try:
                page = self.page_reader(url, timeout=min(3.0, remaining), allowed_domains=[FACILITY_AUTHORITY_DOMAIN])
            except Exception:
                page = {"status": "source_unavailable"}
            websites = _facility_authority_websites(page, clean_facility, city)
            attempts.append({"provider": "official_page", "phase": "facility_authority_profile",
                             "status": "completed" if page.get("status") == "read" else page.get("status", "source_unavailable"),
                             "candidate_count": len(websites), "discovered_via": via,
                             **({"source_url": page["url"]} if websites else {})})
            for host, website in websites.items():
                authorities[host] = page["url"]
                authority_websites[host] = website

        def search_referred_website() -> bool:
            website = next(iter(authority_websites.values()))
            host = urlsplit(website).hostname

            def read_site(url: str) -> dict:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"status": "source_budget_reached"}
                try:
                    return self.page_reader(url, timeout=min(3.5, remaining), allowed_domains=[host])
                except Exception:
                    return {"status": "source_unavailable"}

            landing = read_site(website)
            if urlsplit(source_url(landing.get("url")) or "").hostname != host:
                return False
            search_url = public_doctor_search_url(landing, doc_tokens)
            if not search_url:
                return follow_roster_link(landing, discovery="official_roster_link")
            results = read_site(search_url)
            profiles = []
            if results.get("status") == "read" and source_url(results.get("url")) == search_url:
                for link in results.get("links", []):
                    if not _doctor_name_matches_text(doc_tokens, link["label"]):
                        continue
                    try:
                        url = source_url(urljoin(search_url, link["href"]))
                    except ValueError:
                        continue
                    parsed = urlsplit(url or "")
                    if (parsed.scheme == "https" and parsed.hostname == host and url not in profiles
                            and re.search(r"/(?:doctor|doctors|dokter)/[^/]+/?$", parsed.path, re.I)):
                        profiles.append(url)
            attempts.append({"provider": "official_page", "phase": "official_site_search",
                             "status": "completed" if results.get("status") == "read" else results.get("status", "source_unavailable"),
                             "candidate_count": len(profiles)})
            for profile in profiles[:2]:
                _, record = read_evidence_page(profile)
                if record:
                    record["discovery_method"] = "official_site_search"
                    evidence.append(record)
                    if record["status"] == "matched_at_facility":
                        return True
            return follow_roster_link(landing, discovery="official_roster_link")

        def search_authority_index() -> None:
            variants = _facility_variants(clean_facility, city)
            remaining = deadline - time.monotonic()
            if not variants or remaining <= 0:
                return
            term = " ".join(variants[0])
            url = FACILITY_AUTHORITY_INDEX + "?" + urlencode({"search": term})
            try:
                page = self.page_reader(url, timeout=min(3.0, remaining), allowed_domains=[FACILITY_AUTHORITY_DOMAIN])
            except Exception:
                page = {"status": "source_unavailable"}
            profiles = []
            if page.get("status") == "read" and source_url(page.get("url")) == url:
                for link in page.get("links", []):
                    try:
                        candidate = source_url(urljoin(url, link["href"]))
                    except ValueError:
                        continue
                    if (is_facility_authority_profile(candidate) and candidate not in profiles
                            and _doctor_facility_match(clean_facility, link.get("heading", ""), city=city)):
                        profiles.append(candidate)
            attempts.append({"provider": "official_page", "phase": "facility_authority_index",
                             "status": "completed" if page.get("status") == "read" else page.get("status", "source_unavailable"),
                             "candidate_count": len(profiles)})
            for candidate in profiles[:2]:
                verify_facility_website(candidate, via="official_index")
                if authorities:
                    break

        def jakarta_roster_home() -> str | None:
            nonlocal jakarta_index_checked
            remaining = deadline - time.monotonic()
            if (jakarta_index_checked or not puskesmas or remaining <= 0
                    or not normalize_location(city or "").startswith("jakarta")):
                return None
            jakarta_index_checked = True
            try:
                page = self.page_reader(JAKARTA_HEALTH_INDEX, timeout=min(3.0, remaining),
                                        allowed_domains=["ppid-dinkes.jakarta.go.id"])
            except Exception:
                page = {"status": "source_unavailable"}
            homes = set()
            if page.get("status") == "read" and source_url(page.get("url")) == JAKARTA_HEALTH_INDEX:
                variants = _facility_variants(clean_facility, city)
                for table in page.get("tables", []):
                    headers = [normalize_text(header) for header in table["headers"]]
                    required = {"unit kerja", "alamat", "website unit kerja"}
                    if not required.issubset(headers):
                        continue
                    name_index, address_index, site_index = (headers.index(h) for h in ("unit kerja", "alamat", "website unit kerja"))
                    for row in table["rows"]:
                        if (len(row) <= max(name_index, address_index, site_index)
                                or not any(v in variants for v in _facility_variants(row[name_index], city))
                                or _doctor_location(city, row[address_index]) != "matched"):
                            continue
                        host = _dedicated_puskesmas_host(source_url(row[site_index]), clean_facility, city)
                        if host:
                            homes.add(f"https://{host}/")
            attempts.append({"provider": "official_page", "phase": "jakarta_facility_index",
                             "status": "completed" if page.get("status") == "read" else page.get("status", "source_unavailable"),
                             "candidate_count": len(homes), "source_url": JAKARTA_HEALTH_INDEX})
            return next(iter(homes)) if len(homes) == 1 else None

        def is_official_candidate(url: str | None) -> bool:
            host = (urlsplit(url or "").hostname or "").removeprefix("www.")
            return bool(official_domain(url, domains) or government_doctor_domain(url) or host in authorities)

        def follow_roster_link(page, *, discovery):
            links = linked_doctor_rosters(page)
            links.sort(key=lambda link: not urlsplit(link).path.lower().endswith((".pdf", ".jpg", ".jpeg", ".png", ".webp")))
            for roster_url in links:
                if roster_url in fetched or not is_official_candidate(roster_url):
                    continue
                roster_page, record = read_evidence_page(roster_url)
                status = roster_page.get("status")
                attempts.append({"provider": "official_page", "phase": discovery,
                                 "status": "completed" if status == "read" else status, "source_url": roster_url})
                if record:
                    record["discovery_method"] = discovery
                    evidence.append(record)
                return bool(record and record["status"] == "matched_at_facility")
            return False

        def consider_item(item, record, url, *, follow_roster=False):
            if is_official_candidate(url):
                first_read = url not in fetched
                page, page_record = read_evidence_page(url, item.get("title"), item.get("published"))
                if first_read and url in fetched:
                    status = page.get("status", "source_unavailable")
                    attempts.append({"provider": "official_page", "phase": "official_candidate",
                                     "status": "completed" if status == "read" else status, "source_url": url})
                if record:
                    record["page_status"] = page.get("status")
                if page_record:
                    structured = page_record.get("evidence_structure") in {"schedule_row", "doctor_card"}
                    if structured or not record or ranks[page_record["status"]] >= ranks[record["status"]]:
                        record = page_record
                elif record and page.get("status") == "read":
                    record["page_status"] = "no_doctor_text"
                if follow_roster and (not record or record["status"] != "matched_at_facility"):
                    discovery = "government_roster_link" if government_doctor_domain(url) else "official_roster_link"
                    follow_roster_link(page, discovery=discovery)
            if record:
                record["source_link_status"] = "resolved" if record["source_url"] else "unresolved"
                evidence.append(record)

        roster_urls = [f"https://{domain}{path}" for domain in domains
                       for path in self.official_rosters.get(domain, ())
                       if isinstance(path, str) and path.startswith("/") and not path.startswith("//")][:2]
        for roster_url in ([] if facility_hint else roster_urls):
            page, record = read_evidence_page(roster_url)
            status = page.get("status", "source_unavailable")
            attempts.append({"provider": "official_page", "phase": "official_roster",
                             "status": "completed" if status == "read" else status})
            if record:
                record["discovery_method"] = "server_official_roster"
                evidence.append(record)
                if record["status"] == "matched_at_facility":
                    queries.clear()
                    break

            if follow_roster_link(page, discovery="official_roster_link"):
                queries.clear()
                break

        while queries:
            query, phase = queries.popleft()
            if query.casefold() in seen_queries:
                continue
            if phase == "doctor_city" and any(
                r["status"] == "affiliation_indication" and r["page_status"] == "not_read" and not r["source_stale"]
                and _PRACTICE_CONTEXT_RE.search(r["matched_snippet"]) and not _FORMER_PRACTICE_RE.search(r["matched_snippet"])
                for r in evidence
            ):
                continue
            seen_queries.add(query.casefold())
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                last_error = "upstream_error"
                break
            if phase == "facility_authority" and authority_first and not authority_index_checked:
                authority_index_checked = True
                search_authority_index()
                if authorities:
                    if search_referred_website():
                        break
                    queries.appendleft((f"site:{next(iter(authorities))} {name_query}", "authority_site"))
                else:
                    authority_scheduled = False
                continue
            if lisa_timed_out:
                break
            # Preserve time to open a source after the search. Lisa's browser can
            # complete a slow query successfully after more than 12 seconds.
            reserve = min(3.0, remaining / 3.0)
            search_timeout = min(16.0, remaining - reserve)
            if ((phase == "official_site" and roster_urls)
                    or (phase == "facility_roster" and puskesmas and normalize_location(city or "").startswith("jakarta"))):
                search_timeout = min(8.0, search_timeout)
            if search_timeout < 4.0 and any(a["provider"] == "web_search_live" for a in attempts):
                attempts.append({"provider": "web_search_live", "phase": phase, "status": "budget_exhausted"})
                last_error = last_error or "upstream_error"
                break
            query_started = time.monotonic()
            items, note, waited, read_budget = self._queued_search(
                query, user_agent="MedikaDoctorLookup/1.0", budget=remaining - reserve, read_cap=search_timeout)
            attempts.append({"provider": "web_search_live", "status": note or "completed",
                             "candidate_count": len(items), "phase": phase,
                             "elapsed_ms": round((time.monotonic() - query_started) * 1000),
                             "queue_ms": round(waited * 1000), "read_budget_ms": round(read_budget * 1000),
                             **({"role": "fallback"} if any(a["provider"] == "web_search_live" for a in attempts) else {})})
            count += len(items)
            if note:
                lisa_timed_out = note in {"read_timeout", "queue_timeout"}
                last_error = "upstream_error" if lisa_timed_out else note
            if note in {"quota_exceeded", "not_configured"}:
                break
            if note and phase not in {"facility_authority", "facility_roster"}:
                continue

            def result_priority(item):
                url = source_url(item.get("url"))
                host = _lisa_domain(item)
                title = str(item.get("title") or "")
                if phase == "facility_authority":
                    return (is_facility_authority_profile(url), host == FACILITY_AUTHORITY_DOMAIN and
                            _doctor_facility_match(clean_facility, title, city=city))
                return (is_official_candidate(url), is_official_candidate(f"https://{host}/") if host else False,
                        _doctor_name_matches_text(doc_tokens, title),
                        phase == "facility_roster" and is_doctor_roster_link(url, title))

            items.sort(key=result_priority, reverse=True)
            phase_resolutions = 0
            resolved_items = []
            roster_homes = {}
            resolution_limit = 3 if phase in {"official_site", "authority_site", "facility_authority"} or (not domains and phase == "doctor_facility") else 2
            for original_item in items:
                item = dict(original_item)
                raw_url = item.get("url")
                host = _lisa_domain(item)
                if phase == "facility_roster" and host and _dedicated_puskesmas_host(f"https://{host}/", clean_facility, city):
                    roster_homes.setdefault(host, f"https://{host}/")
                if not source_url(raw_url) and isinstance(raw_url, str):
                    # Cap redirects and leave time to read their destinations.
                    if (raw_url not in resolved and len(resolved) < 8 and phase_resolutions < resolution_limit
                            and deadline-time.monotonic() > 0):
                        resolved[raw_url] = self.url_resolver(raw_url, timeout=min(2.0, deadline-time.monotonic()))
                        phase_resolutions += 1
                    item["url"] = resolved.get(raw_url)
                url = source_url(item.get("url"))
                if is_facility_authority_profile(url):
                    title = str(item.get("title") or "")
                    if (phase != "facility_authority" or not authority_first or not title
                            or _doctor_facility_match(clean_facility, title, city=city)):
                        verify_facility_website(url)
                elif phase != "facility_authority":
                    resolved_items.append((url, item))
                    if phase == "facility_roster" and (roster_host := _dedicated_puskesmas_host(url, clean_facility, city)):
                        roster_homes.setdefault(roster_host, f"https://{roster_host}/")

            if phase == "facility_authority" and authority_first:
                if authorities:
                    if search_referred_website():
                        break
                    queries.appendleft((f"site:{next(iter(authorities))} {name_query}", "authority_site"))

            if phase == "facility_roster":
                home = next(iter(roster_homes.values()), None) or jakarta_roster_home()
                if home:
                    resolved_items.insert(0, (home, {}))

            for url, item in tuple(pending_sources.items()):
                if is_official_candidate(url):
                    resolved_items.insert(0, (url, pending_sources.pop(url)))
            for url, item in resolved_items:
                identity_candidate = strongest_identity(identity_candidate, snippet_identity(doc_tokens, item, checked_at))
                record = _doctor_record(item, doc_tokens, clean_doctor, clean_facility, city, checked_at, aliases=aliases)
                title = str(item.get("title") or "")
                path = urlsplit(url or "").path
                doctor_profile = (record and record["location_status"] != "conflict"
                                  and re.search(r"(?:^|[/_-])(?:dokter|doctors?)(?:[/_.-]|$)", path, re.I))
                facility_roster = (clinic and phase == "facility_roster" and is_doctor_roster_link(url, title)
                                   and _doctor_facility_match(clean_facility, title, city=city))
                if (not domains and city and len(pending_sources) < 6 and url
                        and url.startswith("https://") and not is_official_candidate(url)
                        and (doctor_profile or facility_roster)):
                    pending_sources.setdefault(url, item)
                consider_item(item, record, url, follow_roster=phase in {"official_site", "authority_site", "facility_roster"}
                              or bool(_dedicated_puskesmas_host(url, clean_facility, city)))
                if any(r["status"] == "matched_at_facility" for r in evidence):
                    break
            if any(r["status"] == "matched_at_facility" for r in evidence):
                break
            if pending_sources and not authority_scheduled and not facility_hint:
                authority_scheduled = True
                queries.appendleft((authority_query, "facility_authority"))
        structures = {"schedule_row": 3, "doctor_card": 2, "profile_context": 1}
        evidence.sort(key=lambda r: (ranks[r["status"]], bool(r["source_url"]), r["location_status"] == "matched", structures.get(r.get("evidence_structure"), 0)), reverse=True)
        # Keep independent references, rather than repeated copies of a snippet.
        unique = []
        seen = set()
        for record in evidence:
            key = (record.get("source_url"), record["matched_title"], record["matched_snippet"])
            if key not in seen:
                unique.append(record)
                seen.add(key)
        if unique:
            status, matched = unique[0]["status"], unique[0]
        else:
            status = ("quota_exceeded" if last_error == "quota_exceeded" else "lookup_error") if last_error else "not_found"
            matched = None
        return {"status": status, "matched_record": matched, "candidate_count": count,
                "identity_candidate": identity_candidate,
                "evidence": unique[:5], "attempts": attempts, "checked_at": checked_at,
                "search_incomplete": bool(last_error)}, last_error



class LocalDoctorVerifier:
    """Pluggable doctor verification adapter (local format + QR cross-check; SATUSEHAT-ready)."""

    def verify(
        self,
        doctor_name: str | None,
        sip_number: str | None,
        facility_name: str | None = None,
        qr_text: str | None = None,
    ) -> dict[str, str]:
        name = (doctor_name or "").strip()
        sip = (sip_number or "").strip()
        if name and qr_text:
            doc_tokens = [t for t in core_tokens(name, frozenset({"dr", "drg", "prof", "sp"})) if len(t) >= 3]
            qr_norm = normalize_text(qr_text)
            if doc_tokens and all(tok in qr_norm for tok in doc_tokens[:2]):
                return {"doctor_status": "name_in_qr", "doctor_source": "qr_text_match_only"}
        has_title = bool(name and _MEDICAL_TITLE_RE.search(name))
        has_sip = bool(sip and _SIP_PATTERN_RE.search(sip))
        if has_title or has_sip:
            return {"doctor_status": "format_valid", "doctor_source": "local_pattern"}
        return {"doctor_status": "unverified", "doctor_source": "local_pattern"}


def qr_matches_issuer(
    qr_decode: dict[str, Any] | None,
    facility_name: str | None,
    doctor_name: str | None,
    letter_number: str | None,
) -> bool:
    """Check if a locally decoded QR payload links cleanly to the issuing facility/doctor/letter."""
    if not qr_decode or not qr_decode.get("detected"):
        return False
    raw_text = str(qr_decode.get("decoded_text") or "")
    if not raw_text:
        return False

    combined_norm = normalize_text(raw_text)

    if facility_name:
        fac_tokens = [t for t in core_tokens(facility_name, _FACILITY_STOPWORDS) if len(t) >= 3]
        if fac_tokens and all(t in combined_norm for t in fac_tokens[:2]):
            return True
        # A hospital-like substring in a domain is not verification of its owner.

    if doctor_name:
        doc_tokens = [t for t in core_tokens(doctor_name, frozenset({"dr", "drg", "prof", "sp"})) if len(t) >= 3]
        if doc_tokens and sum(1 for t in doc_tokens if t in combined_norm) >= min(2, len(doc_tokens)):
            return True

    if letter_number:
        compact_no = re.sub(r"[^a-z0-9]+", "", letter_number.casefold())
        compact_qr = re.sub(r"[^a-z0-9]+", "", raw_text.casefold())
        if len(compact_no) >= 5 and compact_no in compact_qr:
            return True

    return False


def _normalize_candidates(result: Any) -> tuple[list[dict[str, Any]], str | None]:
    note: str | None = None
    items = result
    if isinstance(result, tuple) and len(result) == 2:
        items, note = result
    if items is None:
        return [], note
    if isinstance(items, dict):
        return ([items] if items.get("official_name") else []), note
    if isinstance(items, list):
        return [item for item in items if isinstance(item, dict) and item.get("official_name")], note
    return [], note


def _confirmed_facility_hint(name, city, match, ranked):
    """Only use a distinct, unambiguous expansion retaining the requested branch."""
    hint = match["official_name"]
    if (match["match_confidence"] < 0.90 or normalize_text(hint) == normalize_text(name)
            or _is_subunit_candidate(name, hint) or not _doctor_facility_match(name, hint)
            or not location_matches(city, match.get("city", ""), match.get("province", ""))):
        return None
    for _, candidate in ranked:
        if (location_matches(city, candidate.get("city", ""), candidate.get("province", ""), candidate.get("address", ""))
                and (normalize_text(candidate["official_name"]) != normalize_text(hint)
                     or candidate.get("address") != match.get("address"))):
            return None
    return hint


class EntityDirectory:
    """Live facility lookup and doctor evidence from public sources."""

    _PROVIDER_LABELS: dict[str, str] = {
        "google_places": "Google Places",
        "web_search": "Web Search (Internal)",
    }

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        google_adapter: Any = None,
        web_search_adapter: Any = None,
        live_adapter: Any = None,
        doctor_verifier: LocalDoctorVerifier | Any | None = None,
        quota: PlacesQuotaGuard | None = None,
    ):
        self.settings = settings or Settings()
        self.quota = quota or PlacesQuotaGuard(self.settings.runtime)
        self.google_adapter = (
            google_adapter
            if google_adapter is not None
            else GooglePlacesAdapter(
                self.settings.google_places_api_key,
                timeout=self.settings.directory_timeout,
                quota=self.quota,
                monthly_limit=self.settings.google_places_monthly_limit,
                daily_limit=self.settings.google_places_daily_limit,
                scope=self.settings.directory_scope,
            )
        )
        self.web_search_adapter = (
            web_search_adapter
            if web_search_adapter is not None
            else WebSearchAdapter(
                self.settings.web_search_base_url,
                timeout=self.settings.web_search_timeout,
                count=self.settings.web_search_count,
                lang=self.settings.web_search_lang,
                scope=self.settings.directory_scope,
                official_sources=self.settings.doctor_official_sources,
                official_rosters=self.settings.doctor_official_rosters,
                references=PublicDirectory(self.settings.runtime),
            )
        )
        self._custom_live_adapter = live_adapter
        self.doctor_verifier = doctor_verifier if doctor_verifier is not None else LocalDoctorVerifier()
        configured_default = (self.settings.default_search_provider or "web_search").strip().casefold()
        self.default_provider = configured_default if configured_default in self._PROVIDER_LABELS else "web_search"
        configured_fallback = (getattr(self.settings, "directory_fallback", "google_places") or "google_places").strip().casefold()
        self.fallback_provider = configured_fallback if configured_fallback in {"google_places", "web_search", "none"} else "google_places"

    def _retry_doctor(self, first, doctor, facility, city, hint):
        try:
            second, note = self.web_search_adapter.lookup_doctor(doctor, facility, city, facility_hint=hint)
        except Exception:
            second, note = {}, "upstream_error"
        attempts = first.get("attempts", []) + (second.get("attempts") or (
            [{"provider": "web_search_live", "phase": "confirmed_facility", "status": note}] if note else []))
        ranks = {"matched_at_facility": 3, "affiliation_indication": 2, "doctor_found_unlinked": 1}
        best, other = first, second
        if ranks.get(second.get("status"), 0) > ranks.get(first["status"], 0):
            best, other = second, first
        result = {**best, "attempts": attempts, "search_incomplete": bool(note or second.get("search_incomplete")),
                  "identity_candidate": strongest_identity(first.get("identity_candidate"), second.get("identity_candidate")),
                  "evidence": (best.get("evidence", []) + other.get("evidence", []))[:5]}
        if note and first["status"] == "not_found":
            result["status"] = "quota_exceeded" if note == "quota_exceeded" else "lookup_error"
        return result, note

    def facility_chain(self, profile: str | None = None) -> list[str]:
        primary = profile or self.default_provider
        chain = [primary]
        if self.fallback_provider != "none":
            # Keep legacy configuration compatible when the primary is changed.
            chain.append("google_places" if primary == "web_search" else "web_search")
        return chain

    def has_provider(self, profile: str) -> bool:
        return (profile or "").strip().casefold() in self._PROVIDER_LABELS

    def provider_label(self, profile: str | None = None) -> str:
        key = (profile or self.default_provider).strip().casefold()
        return self._PROVIDER_LABELS.get(key, key)

    def is_provider_configured(self, profile: str) -> bool:
        key = (profile or "").strip().casefold()
        if key == "google_places":
            return bool(getattr(self.google_adapter, "is_configured", lambda: bool(self.settings.google_places_api_key))())
        if key == "web_search":
            return bool(getattr(self.web_search_adapter, "is_configured", lambda: self.settings.validate_web_search())())
        return False

    def list_public_providers(self, *, check_live: bool = False) -> list[dict[str, Any]]:
        google_configured = self.is_provider_configured("google_places")
        web_configured = self.is_provider_configured("web_search")
        web_ready: bool | None = None
        if web_configured and check_live:
            checker = getattr(self.web_search_adapter, "check_health", None)
            web_ready = bool(checker()) if callable(checker) else True
        elif not web_configured:
            web_ready = False

        google_ready: bool | None = True if google_configured else False
        return [
            {
                "id": "google_places",
                "label": self._PROVIDER_LABELS["google_places"],
                "description": "Google Places API · Peta terstruktur",
                "default": self.default_provider == "google_places",
                "configured": google_configured,
                "ready": google_ready,
            },
            {
                "id": "web_search",
                "label": self._PROVIDER_LABELS["web_search"],
                "description": "Layanan pencarian web internal",
                "default": self.default_provider == "web_search",
                "configured": web_configured,
                "ready": web_ready,
            },
        ]

    def verify(
        self,
        raw_fields: dict[str, Any],
        qr_decode: dict[str, Any] | None = None,
        *,
        provider: str | None = None,
    ) -> dict[str, Any]:
        active_profile = (provider or self.default_provider).strip().casefold()
        if not self.has_provider(active_profile):
            raise ValueError(f"Unknown facility search provider: {provider}")
        facility_name = raw_fields.get("facility_name")
        facility_name = facility_name.strip() if isinstance(facility_name, str) else ""
        doctor_name = raw_fields.get("doctor_name")
        doctor_name = doctor_name.strip() if isinstance(doctor_name, str) else ""
        doc_type = raw_fields.get("document_type")
        is_sick_letter = doc_type is None or doc_type == "sick_letter"
        city_candidates = [
            raw_fields.get("facility_city"),
            raw_fields.get("issue_city"),
            raw_fields.get("facility_address"),
        ]
        query_city = next((c.strip() for c in city_candidates if isinstance(c, str) and c.strip()), "")
        explicit_city = next(
            (c.strip() for c in (raw_fields.get("facility_city"), raw_fields.get("issue_city")) if isinstance(c, str) and c.strip()),
            "",
        )

        qr_matched = qr_matches_issuer(
            qr_decode,
            facility_name or None,
            doctor_name or None,
            raw_fields.get("letter_number") if isinstance(raw_fields.get("letter_number"), str) else None,
        )
        doc_info = self.doctor_verifier.verify(
            doctor_name or None,
            raw_fields.get("sip_number") if isinstance(raw_fields.get("sip_number"), str) else None,
            facility_name or None,
            str(qr_decode.get("decoded_text") or "") if qr_decode else None,
        )

        facility_status = "unverified"
        matched_record: dict[str, Any] | None = None
        lookup_provider: str | None = None
        lookup_attempts: list[dict[str, Any]] = []
        cross_check_reason: str | None = None
        ranked = []

        web_has_doctor_lookup = callable(getattr(self.web_search_adapter, "lookup_doctor", None))
        doctor_lookup_enabled = bool(
            self.settings.live_directory
            and self.is_provider_configured("web_search")
            and web_has_doctor_lookup
        )
        doctor_lookup_status = "unverified"
        doctor_matched_record: dict[str, Any] | None = None
        doctor_lookup_provider: str | None = None
        doctor_lookup_attempts: list[dict[str, Any]] = []
        doctor_evidence: list[dict[str, Any]] = []
        doctor_search_incomplete = False
        doctor_checked_at = None

        should_run_doctor_lookup = bool(doctor_lookup_enabled and is_sick_letter and doctor_name and facility_name)

        def _run_doctor_lookup() -> tuple[dict[str, Any], str | None]:
            return self.web_search_adapter.lookup_doctor(doctor_name, facility_name, explicit_city or None)

        doctor_pool: ThreadPoolExecutor | None = None
        doctor_future = None
        if should_run_doctor_lookup:
            if not is_sufficient_doctor_name(doctor_name):
                doctor_lookup_status = "insufficient_name"
                should_run_doctor_lookup = False
            elif facility_name and self.settings.live_directory:
                doctor_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="medika-doc")
                doctor_future = doctor_pool.submit(_run_doctor_lookup)

        try:
            if facility_name and self.settings.live_directory:
                if (
                    self.settings.directory_scope == JABODETABEK_SCOPE
                    and explicit_city
                    and is_explicitly_outside_jabodetabek(explicit_city)
                ):
                    facility_status = "out_of_scope"
                else:
                    candidates: list[dict[str, Any]] = []
                    google_note: str | None = None

                    if self._custom_live_adapter is not None and provider is None:
                        # Send ONLY facility_name and city; never patient identity, diagnosis, or images.
                        candidates, google_note = _normalize_candidates(
                            self._custom_live_adapter.lookup(facility_name, explicit_city or None)
                        )
                    elif active_profile == "web_search":
                        # Send ONLY facility_name and city; never patient identity, diagnosis, or images.
                        candidates, google_note = _normalize_candidates(
                            self.web_search_adapter.lookup(facility_name, explicit_city or None)
                        )
                        lookup_attempts.append({
                            "provider": "web_search_live",
                            "status": google_note or "completed",
                            "candidate_count": len(candidates),
                        })
                    else:
                        # Google Places API (New) Text Search Pro with hard daily and monthly free-tier caps.
                        candidates, google_note = _normalize_candidates(
                            self.google_adapter.lookup(facility_name, explicit_city or None)
                        )
                        lookup_attempts.append({
                            "provider": "google_places_live",
                            "status": google_note or "completed",
                            "candidate_count": len(candidates),
                        })

                    def _rank_candidates(raw_candidates: list[dict[str, Any]]) -> list[tuple[float, dict[str, Any]]]:
                        items: list[tuple[float, dict[str, Any]]] = []
                        for rec in raw_candidates:
                            sim = facility_similarity(
                                facility_name,
                                rec["official_name"],
                                candidate_address=rec.get("address", ""),
                                candidate_city=rec.get("city", ""),
                                candidate_province=rec.get("province", ""),
                            )
                            if sim >= 0.84:
                                items.append((sim, rec))

                        def sort_key(item: tuple[float, dict[str, Any]]) -> tuple[int, int, float]:
                            sim, rec = item
                            city_hit = (
                                1
                                if (
                                    query_city
                                    and location_matches(
                                        query_city,
                                        rec.get("city", ""),
                                        rec.get("province", ""),
                                        rec.get("address", ""),
                                    )
                                )
                                else 0
                            )
                            not_subunit = 0 if _is_subunit_candidate(facility_name, rec["official_name"]) else 1
                            return (city_hit, not_subunit, sim)

                        items.sort(key=sort_key, reverse=True)
                        return items

                    ranked = _rank_candidates(candidates)
                    effective_note = google_note

                    def _has_confirmed_match(items):
                        if not query_city:
                            return bool(items)
                        return any(location_matches(query_city, rec.get("city", ""),
                                                    rec.get("province", ""), rec.get("address", ""))
                                   for _, rec in items)

                    if (
                        not _has_confirmed_match(ranked)
                        and provider is None
                        and self._custom_live_adapter is None
                        and self.fallback_provider != "none"
                        and self.is_provider_configured("google_places" if active_profile == "web_search" else "web_search")
                    ):
                        fallback_key = "google_places" if active_profile == "web_search" else "web_search"
                        fallback_adapter = self.google_adapter if fallback_key == "google_places" else self.web_search_adapter
                        fb_candidates, fb_note = _normalize_candidates(
                            fallback_adapter.lookup(facility_name, explicit_city or None)
                        )
                        lookup_attempts.append({
                            "provider": fallback_key + "_live",
                            "status": fb_note or "completed",
                            "candidate_count": len(fb_candidates),
                            "role": "fallback",
                        })
                        fb_ranked = _rank_candidates(fb_candidates)
                        if fb_ranked:
                            ranked = _rank_candidates([rec for _, rec in ranked] + fb_candidates)
                            cross_check_reason = f"fallback_after_{active_profile}_{google_note or 'no_match'}"
                            effective_note = fb_note
                        elif fb_note in {"quota_exceeded", "upstream_error", "schema_error"}:
                            effective_note = fb_note
                        elif google_note in {"quota_exceeded", "upstream_error", "schema_error"}:
                            effective_note = google_note
                        else:
                            effective_note = fb_note

                    if ranked:
                        best_sim, best_rec = ranked[0]
                        lookup_provider = best_rec.get("source")
                        if query_city:
                            city_hit = next(
                                (
                                    (sim, rec)
                                    for sim, rec in ranked
                                    if location_matches(
                                        query_city,
                                        rec.get("city", ""),
                                        rec.get("province", ""),
                                        rec.get("address", ""),
                                    )
                                ),
                                None,
                            )
                            if city_hit is not None:
                                sim, rec = city_hit
                                lookup_provider = rec.get("source")
                                facility_status = "matched_live"
                                matched_record = {**rec, "match_confidence": round(sim, 3)}
                            else:
                                from .locations import issuance_relationship

                                relationship = issuance_relationship(
                                    query_city,
                                    best_rec.get("city"),
                                    reference_province=best_rec.get("province", ""),
                                )
                                fac_core = core_tokens(facility_name, _FACILITY_STOPWORDS)
                                specific_match = best_sim >= 0.90 and len(fac_core) >= 2
                                has_known_city = bool(best_rec.get("city") or best_rec.get("province"))
                                if relationship["relation"] == "broader_region":
                                    facility_status = "matched_region"
                                    matched_record = {**best_rec, "match_confidence": round(best_sim, 3)}
                                elif specific_match and explicit_city and has_known_city:
                                    # Live map entries are non-authoritative place references, never hard-failing city_mismatch.
                                    facility_status = "reference_conflict"
                                    matched_record = {**best_rec, "match_confidence": round(best_sim, 3)}
                                else:
                                    facility_status = "matched_name_only"
                                    matched_record = {**best_rec, "match_confidence": round(best_sim, 3)}
                        else:
                            facility_status = "matched_name_only"
                            matched_record = {**best_rec, "match_confidence": round(best_sim, 3)}
                    elif effective_note in {"quota_exceeded", "rate_limited"}:
                        facility_status = "quota_exceeded"
                    elif effective_note in {"upstream_error", "schema_error", "not_configured"} or (
                        len(lookup_attempts) == 1 and lookup_attempts[0]["status"] in {"upstream_error", "schema_error"}
                    ):
                        facility_status = "lookup_error"

            if doctor_future is not None:
                try:
                    doc_result, doc_note = doctor_future.result()
                except Exception:
                    doc_result, doc_note = {"status": "lookup_error", "matched_record": None, "candidate_count": 0}, "upstream_error"
                if (isinstance(self.web_search_adapter, WebSearchAdapter)
                        and not doc_note and not doc_result.get("search_incomplete")
                        and doc_result.get("status") in {"not_found", "doctor_found_unlinked", "affiliation_indication"}
                        and facility_status == "matched_live" and matched_record and explicit_city):
                    hint = _confirmed_facility_hint(facility_name, explicit_city, matched_record, ranked)
                    if hint:
                        doc_result, doc_note = self._retry_doctor(doc_result, doctor_name, facility_name, explicit_city, hint)
                if isinstance(self.web_search_adapter, WebSearchAdapter):
                    doc_result = assess_candidates(extract_doctor_core_tokens(doctor_name), doc_result)
                if (isinstance(self.web_search_adapter, WebSearchAdapter)
                        and doc_result.get("status") in {"not_found", "lookup_error", "name_only", "medical_education", "identity_uncertain"}
                        and doc_note not in {"not_configured", "quota_exceeded", "schema_error"}
                        and not any(a.get("status") in {"queue_timeout", "quota_exceeded", "schema_error"}
                                    for a in doc_result.get("attempts", []))):
                    doc_result = search_identity(self.web_search_adapter, extract_doctor_core_tokens(doctor_name), doc_result)
                if doc_note != "not_configured":
                    doctor_lookup_status = str(doc_result.get("status") or "not_found")
                    doctor_matched_record = doc_result.get("matched_record")
                    doctor_evidence = doc_result.get("evidence", [])
                    doctor_search_incomplete = bool(doc_result.get("search_incomplete"))
                    doctor_checked_at = doc_result.get("checked_at")
                    doctor_lookup_provider = ("public_directory" if (doctor_matched_record or {}).get("source") == "public_directory"
                                              else "web_search_live")
                    raw_attempts = doc_result.get("attempts")
                    if isinstance(raw_attempts, list) and raw_attempts:
                        doctor_lookup_attempts.extend(raw_attempts)
                    elif doctor_lookup_status != "insufficient_name":
                        doctor_lookup_attempts.append({
                            "provider": "web_search_live",
                            "status": doc_note or "completed",
                            "candidate_count": int(doc_result.get("candidate_count") or 0),
                        })
        finally:
            if doctor_pool is not None:
                doctor_pool.shutdown(wait=True)

        if len(lookup_attempts) > 1:
            reference_scope = self.settings.directory_scope + "_live_fallback_chain"
        elif active_profile == "web_search":
            reference_scope = (
                "jabodetabek_live_web_search_only"
                if self.settings.directory_scope == JABODETABEK_SCOPE
                else "indonesia_live_web_search_only"
            )
        else:
            reference_scope = (
                "jabodetabek_live_places_only"
                if self.settings.directory_scope == JABODETABEK_SCOPE
                else "indonesia_live_places_only"
            )
        return {
            "facility_status": facility_status,
            "matched_record": matched_record,
            "qr_matches_issuer": qr_matched,
            "lookup_mode": "pure_live",
            "lookup_enabled": bool(self.settings.live_directory),
            "lookup_scope": self.settings.directory_scope,
            "lookup_provider": lookup_provider,
            "requested_provider": active_profile,
            "lookup_attempts": lookup_attempts,
            "cross_check_reason": cross_check_reason,
            "reference_scope": reference_scope,
            "doctor_lookup_status": doctor_lookup_status,
            "doctor_lookup_enabled": doctor_lookup_enabled,
            "doctor_lookup_provider": doctor_lookup_provider,
            "doctor_matched_record": doctor_matched_record,
            "doctor_lookup_attempts": doctor_lookup_attempts,
            "doctor_evidence": doctor_evidence,
            "doctor_search_incomplete": doctor_search_incomplete,
            "doctor_checked_at": doctor_checked_at,
            **doc_info,
        }

    def status(self) -> dict[str, Any]:
        configured = self.is_provider_configured("google_places")
        monthly_limit = max(0, int(self.settings.google_places_monthly_limit))
        daily_limit = max(0, int(self.settings.google_places_daily_limit))
        monthly_used = self.quota.used_monthly("google_places") if hasattr(self.quota, "used_monthly") else 0
        daily_used = self.quota.used_daily("google_places") if hasattr(self.quota, "used_daily") else 0
        scope_label = "Jabodetabek" if self.settings.directory_scope == JABODETABEK_SCOPE else "seluruh Indonesia"
        providers: dict[str, Any] = {
            "google_places": {
                "role": "primary" if self.default_provider == "google_places" else ("fallback" if self.fallback_provider != "none" else "comparison"),
                "configured": configured,
                "sku_tier": "text_search_pro",
                "monthly_limit": monthly_limit,
                "monthly_used": monthly_used,
                "monthly_remaining": max(0, monthly_limit - monthly_used),
                "daily_limit": daily_limit,
                "daily_used": daily_used,
                "daily_remaining": max(0, daily_limit - daily_used),
            },
        }
        if self.is_provider_configured("web_search"):
            web_role = (
                "primary"
                if self.default_provider == "web_search"
                else ("fallback" if self.fallback_provider != "none" else "comparison")
            )
            providers["web_search"] = {
                "role": web_role,
                "configured": True,
            }
        return {
            "mode": "pure_live",
            "scope": self.settings.directory_scope,
            "default_provider": self.default_provider,
            "live_lookup_enabled": bool(self.settings.live_directory),
            "doctor_lookup_enabled": bool(self.settings.live_directory and self.is_provider_configured("web_search")),
            "providers": providers,
            "fallback_chain": self.facility_chain(),
            "coverage": f"Pencarian lokasi cakupan {scope_label}; urutan server: {' → '.join(self.facility_chain())}. Sinyal pendukung, bukan registri izin Kemenkes/Dinkes.",
        }

    def close(self) -> None:
        for adapter in (self.google_adapter, self.web_search_adapter, self._custom_live_adapter):
            closer = getattr(adapter, "close", None)
            if callable(closer):
                closer()
