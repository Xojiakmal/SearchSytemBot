"""Markaziy konfiguratsiya: barcha sozlamalar .env yoki muhit o'zgaruvchilaridan o'qiladi."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


def _split_csv(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [v.strip() for v in str(value).split(",") if v.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Umumiy ---
    app_name: str = "SearchingSystem"
    environment: Literal["dev", "prod", "test"] = "dev"
    log_level: str = "INFO"

    # --- Telegram ---
    bot_token: str | None = None
    telegram_api_base: str = "https://api.telegram.org"
    # Oddiy Bot API 50 MB gacha fayl yuborishga ruxsat beradi; lokal Bot API server bilan 2000 MB.
    telegram_upload_limit_mb: int = 50
    admin_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)

    # --- Ma'lumotlar omborlari ---
    # PostgreSQL metadata uchun (dev/test rejimida sqlite ham ishlaydi).
    database_url: str = "postgresql+psycopg://searching:searching@localhost:5432/searching"
    # SQLite: yo'nalishlar (kataloglar) uchun.
    catalog_db_path: Path = BASE_DIR / "data" / "catalog.sqlite3"

    # --- Navbat (Celery + Redis) ---
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str | None = None
    celery_always_eager: bool = False
    search_concurrency: int = 4
    media_concurrency: int = 2

    # --- Fayllar ---
    data_dir: Path = BASE_DIR / "data"
    public_base_url: str = "http://localhost:8000"
    file_ttl_hours: int = 24
    min_free_disk_mb: int = 1024

    # --- Video cheklovlari ---
    max_clip_seconds: int = 30 * 60
    max_source_duration: int = 6 * 60 * 60
    max_full_download_seconds: int = 30 * 60
    max_ranges_per_request: int = 10
    video_max_height: int = 1080
    cut_mode: Literal["precise", "fast"] = "precise"
    section_padding_seconds: int = 8

    # --- Qidiruv ---
    search_platforms: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["youtube", "bilibili", "dailymotion", "peertube"]
    )
    search_languages: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["uz", "en", "ru", "tr", "ja", "zh", "de", "ko", "es"]
    )
    search_results_per_query: int = 8
    search_enrich_top: int = 12
    search_return_top: int = 30
    search_min_views: int = 0
    search_query_timeout: int = 25
    search_cache_ttl: int = 6 * 60 * 60
    crawl_interval_hours: int = 12

    # --- Claude (ixtiyoriy) - so'rovni ko'p tilga kengaytirish uchun ---
    llm_enabled: bool = True
    llm_model: str = "claude-opus-5-5"
    llm_timeout: float = 45.0
    translator_enabled: bool = True

    # --- Bloklashga qarshi himoya ---
    proxies: Annotated[list[str], NoDecode] = Field(default_factory=list)
    proxy_file: Path | None = None
    proxy_fail_threshold: int = 3
    proxy_cooldown_seconds: int = 300
    rotate_user_agent: bool = True
    download_retries: int = 3
    ytdlp_cookies_file: Path | None = None
    ytdlp_js_runtime: str | None = "node"

    # --- Foydalanuvchi limitlari ---
    rate_limit_per_minute: int = 8
    max_active_jobs_per_user: int = 4

    # --- API / panel ---
    api_keys: Annotated[list[str], NoDecode] = Field(default_factory=list)
    admin_token: str | None = None

    @field_validator("admin_ids", mode="before")
    @classmethod
    def _parse_admin_ids(cls, v):
        return [int(x) for x in _split_csv(v)]

    @field_validator("search_platforms", "search_languages", "proxies", "api_keys", mode="before")
    @classmethod
    def _parse_csv(cls, v):
        return _split_csv(v)

    @field_validator("search_platforms", "search_languages", mode="after")
    @classmethod
    def _lower(cls, v):
        return [x.lower() for x in v]

    # --- Hosila yo'llar ---
    @property
    def download_dir(self) -> Path:
        return self.data_dir / "downloads"

    @property
    def output_dir(self) -> Path:
        return self.data_dir / "clips"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def broker_url(self) -> str:
        return self.celery_broker_url or self.redis_url

    @property
    def telegram_upload_limit_bytes(self) -> int:
        return self.telegram_upload_limit_mb * 1024 * 1024

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.download_dir, self.output_dir, self.log_dir, self.catalog_db_path.parent):
            d.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.ensure_dirs()
    return s
