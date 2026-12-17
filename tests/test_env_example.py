"""`.env.example` docker compose bilan ham to'g'ri o'qilishi kerak."""

import re
from pathlib import Path

ENV_EXAMPLE = Path(__file__).resolve().parent.parent / ".env.example"


def test_no_inline_comments_in_env_example():
    # docker compose "KEY=   # izoh" dagi izohni qiymat deb o'qiydi — izohlar faqat alohida qatorda bo'lishi kerak
    bad = [ln for ln in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
           if re.match(r"^[A-Z0-9_]+=", ln) and "#" in ln]
    assert not bad, f"Satr-oxiri izohlari: {bad}"


def test_env_example_loads_into_settings(tmp_path, monkeypatch):
    from app.config import Settings

    for key in ("ADMIN_IDS", "API_KEYS", "PROXIES", "SEARCH_PLATFORMS", "BOT_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    s = Settings(_env_file=str(ENV_EXAMPLE))
    assert s.admin_ids == [] and s.api_keys == [] and s.proxies == []
    assert s.search_platforms == ["youtube", "bilibili", "dailymotion", "peertube"]
