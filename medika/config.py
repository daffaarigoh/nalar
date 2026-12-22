from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .doctor_sources import DEFAULT_OFFICIAL_SOURCES, DEFAULT_OFFICIAL_ROSTERS, official_sources_from_env, official_rosters_from_env

ROOT = Path(__file__).resolve().parents[1]


def read_env(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            result[key.strip()] = value.strip().strip('"').strip("'")
    return result


@dataclass
class Settings:
    runtime: Path = field(default_factory=lambda: ROOT / "runtime")
    source_env: Path = field(default_factory=lambda: ROOT / ".env.provider")
    base_url: str = field(default="", repr=False)
    api_key: str = field(default="", repr=False)
    model: str = ""
    dns_absolute: bool = False
    timeout: float = 150
    max_file_bytes: int = 10 * 1024 * 1024
    max_pages: int = 10
    max_pixels: int = 30_000_000
    port: int = 8096
    host: str = "127.0.0.1"
    allowed_hosts: tuple[str, ...] = ()
    max_workers: int = 4
    max_queue: int = 24
    require_token: str = field(default="", repr=False)
    live_directory: bool = False
    directory_timeout: float = 4.0
    directory_scope: str = "indonesia"
    google_places_api_key: str = field(default="", repr=False)
    google_places_monthly_limit: int = 4500
    google_places_daily_limit: int = 150
    web_search_base_url: str = field(default="", repr=False)
    web_search_timeout: float = 20.0
    web_search_count: int = 5
    web_search_lang: str = "id"
    default_search_provider: str = "web_search"
    directory_fallback: str = "google_places"
    doctor_official_sources: dict[str, tuple[str, ...]] = field(default_factory=lambda: dict(DEFAULT_OFFICIAL_SOURCES))
    doctor_official_rosters: dict[str, tuple[str, ...]] = field(default_factory=lambda: dict(DEFAULT_OFFICIAL_ROSTERS))
    ai_detection_enabled: bool = True
    ai_threshold: float = 0.95
    ai_model_path: Path | None = None
    ai_threads: int = 2
    independent_ocr_enabled: bool = True
    ocr_min_confidence: float = 0.85
    identity_mode: str = "single_operator"
    identity_secret: str = field(default="", repr=False)
    retention_days: int = 0
    decision_url: str = field(default="", repr=False)

    @classmethod
    def load(cls) -> "Settings":
        local = read_env(ROOT / ".env")
        def get(name: str, default: str = "") -> str:
            return os.environ.get(name, local.get(name, default))
        source = Path(get("MEDIKA_SIMPUL_ENV", str(ROOT / ".env.provider")))
        shared = read_env(source)
        configured_page_limit = int(get("MEDIKA_MAX_PAGES", "10"))
        workers = max(1, min(16, int(get("MEDIKA_MAX_WORKERS", "4"))))
        queue_cap = max(workers, min(128, int(get("MEDIKA_MAX_QUEUE", "24"))))
        allowed_hosts = tuple(h.strip().lower() for h in get("MEDIKA_ALLOWED_HOSTS", "").split(",") if h.strip())
        sources = official_sources_from_env(get("MEDIKA_DOCTOR_OFFICIAL_SOURCES", ""))
        return cls(
            runtime=Path(get("MEDIKA_RUNTIME_DIR", str(ROOT / "runtime"))),
            source_env=source,
            decision_url=get("MEDIKA_DECISION_URL", "").strip().rstrip("/"),
            base_url=get("MEDIKA_MODEL_URL", shared.get("MODEL_URL", "")).rstrip("/"),
            api_key=get("MEDIKA_MODEL_API_KEY", shared.get("MODEL_API_KEY", "")),
            model=get("MEDIKA_MODEL_NAME", "qwen-38"),
            dns_absolute=get("MEDIKA_DNS_ABSOLUTE", shared.get("MODEL_DNS_ABSOLUTE", "false")).lower() in {"1", "true", "yes"},
            max_pages=configured_page_limit if configured_page_limit > 0 else 10,
            port=int(get("MEDIKA_PORT", "8096")),
            host=get("MEDIKA_HOST", "127.0.0.1"),
            allowed_hosts=allowed_hosts,
            max_workers=workers,
            max_queue=queue_cap,
            require_token=get("MEDIKA_ACCESS_TOKEN"),
            live_directory=get("MEDIKA_LIVE_DIRECTORY", "true").lower() in {"1", "true", "yes"},
            directory_timeout=float(get("MEDIKA_DIRECTORY_TIMEOUT", "4.0")),
            directory_scope=get("MEDIKA_DIRECTORY_SCOPE", "indonesia").strip().casefold() or "indonesia",
            google_places_api_key=get("MEDIKA_GOOGLE_PLACES_API_KEY", "").strip(),
            google_places_monthly_limit=max(0, int(get("MEDIKA_GOOGLE_PLACES_MONTHLY_LIMIT", "4500"))),
            google_places_daily_limit=max(0, int(get("MEDIKA_GOOGLE_PLACES_DAILY_LIMIT", "150"))),
            web_search_base_url=get("MEDIKA_WEB_SEARCH_URL", "").strip().rstrip("/"),
            web_search_timeout=max(1.0, float(get("MEDIKA_WEB_SEARCH_TIMEOUT", "20.0"))),
            web_search_count=max(1, min(20, int(get("MEDIKA_WEB_SEARCH_COUNT", "5")))),
            web_search_lang=get("MEDIKA_WEB_SEARCH_LANG", "id").strip() or "id",
            default_search_provider=(
                get("MEDIKA_DIRECTORY_PROVIDER", "web_search").strip().casefold()
                if get("MEDIKA_DIRECTORY_PROVIDER", "web_search").strip().casefold() in {"google_places", "web_search"}
                else "web_search"
            ),
            directory_fallback=(
                get("MEDIKA_DIRECTORY_FALLBACK", "google_places").strip().casefold()
                if get("MEDIKA_DIRECTORY_FALLBACK", "google_places").strip().casefold() in {"google_places", "web_search", "none"}
                else "google_places"
            ),
            ai_detection_enabled=get("MEDIKA_AI_DETECTION", "true").lower() in {"1", "true", "yes"},
            doctor_official_sources=sources,
            doctor_official_rosters=official_rosters_from_env(get("MEDIKA_DOCTOR_OFFICIAL_ROSTERS", ""), sources),
            ai_threshold=float(get("MEDIKA_AI_THRESHOLD", "0.95")),
            ai_model_path=Path(get("MEDIKA_AI_MODEL_PATH")) if get("MEDIKA_AI_MODEL_PATH") else None,
            ai_threads=max(1, int(get("MEDIKA_AI_THREADS", "2"))),
            independent_ocr_enabled=get("MEDIKA_INDEPENDENT_OCR", "true").lower() in {"1", "true", "yes"},
            ocr_min_confidence=float(get("MEDIKA_OCR_MIN_CONFIDENCE", "0.85")),
            identity_mode=get("MEDIKA_IDENTITY_MODE", "single_operator"),
            identity_secret=get("MEDIKA_IDENTITY_SECRET"),
            retention_days=max(0, int(get("MEDIKA_RETENTION_DAYS", "0"))),
        )

    @staticmethod
    def validate_url(base_url: str, api_key: str, *, require_key: bool = True) -> bool:
        url = urlsplit(base_url)
        has_key = bool(api_key) if require_key else True
        return bool(url.scheme in {"http", "https"} and url.hostname and has_key and not url.username and not url.password and not url.query and not url.fragment)

    def validate_provider(self) -> bool:
        return self.validate_url(self.base_url, self.api_key, require_key=True)

    def validate_web_search(self) -> bool:
        return self.validate_url(self.web_search_base_url, "", require_key=False)

    def prepare(self) -> None:
        self.runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
        (self.runtime / "uploads").mkdir(mode=0o700, exist_ok=True)
        (self.runtime / "directory").mkdir(mode=0o700, exist_ok=True)

