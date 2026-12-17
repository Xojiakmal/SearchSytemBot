"""Testlar uchun izolyatsiya qilingan muhit: vaqtinchalik SQLite, xotiradagi kesh, eager Celery."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="searching-tests-"))
os.environ.update({
    "ENVIRONMENT": "test",
    "DATA_DIR": str(_TMP / "data"),
    "DATABASE_URL": f"sqlite:///{_TMP / 'meta.db'}",
    "CATALOG_DB_PATH": str(_TMP / "catalog.sqlite3"),
    "REDIS_URL": "memory://",
    "CELERY_ALWAYS_EAGER": "true",
    "LLM_ENABLED": "false",
    "TRANSLATOR_ENABLED": "false",
    "ADMIN_TOKEN": "test-admin-token",
    "BOT_TOKEN": "",
    "API_KEYS": "",
    "PUBLIC_BASE_URL": "http://testserver",
    "MIN_FREE_DISK_MB": "10",
    "RATE_LIMIT_PER_MINUTE": "1000",
    "MAX_ACTIVE_JOBS_PER_USER": "50",
    "SEARCH_ENRICH_TOP": "0",
})

from app.config import get_settings  # noqa: E402

get_settings.cache_clear()


@pytest.fixture(scope="session", autouse=True)
def _init_db():
    from app.db.session import init_db

    init_db()
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _clear_memory_cache():
    from app.core import cache

    cache._memory._data.clear()
    yield


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory) -> Path:
    from app.core.ffmpeg import make_test_video

    return make_test_video(tmp_path_factory.mktemp("media") / "sample.mp4", seconds=12, height=240)


@pytest.fixture
def settings():
    return get_settings()


@pytest.fixture
def fake_ytdlp(monkeypatch, sample_video):
    """yt-dlp'ni lokal test videosi bilan almashtiradi (internet kerak emas)."""
    from app.core import ffmpeg, ytdlp_client

    calls = {"info": 0, "download": []}

    def fake_info(url):
        calls["info"] += 1
        return {"id": "abc", "title": "Test video: santexnika", "duration": 12.0, "extractor_key": "Youtube",
                "live_status": "not_live"}

    def fake_download(url, out_dir, *, basename, section=None, precise=True, max_height=1080, on_progress=None):
        out_dir.mkdir(parents=True, exist_ok=True)
        calls["download"].append(section)
        if on_progress:
            on_progress(50.0)
        target = out_dir / f"{basename}.mp4"
        if section:
            ffmpeg.cut(sample_video, target, section[0], section[1] - section[0], mode="precise")
        else:
            shutil.copy(sample_video, target)
        return target, {"id": "abc"}

    monkeypatch.setattr(ytdlp_client, "extract_info", fake_info)
    monkeypatch.setattr(ytdlp_client, "download", fake_download)
    # validate_url DNS so'rovisiz ishlashi uchun
    from app.core import media_service, requests_service

    monkeypatch.setattr(media_service, "validate_url", lambda u: u)
    monkeypatch.setattr(requests_service, "validate_url", lambda u: u)
    return calls
