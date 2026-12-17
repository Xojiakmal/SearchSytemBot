"""Haqiqiy internet bilan testlar. Ishga tushirish:  RUN_NETWORK_TESTS=1 uv run pytest -m network"""

import os

import pytest

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(os.environ.get("RUN_NETWORK_TESTS") != "1", reason="RUN_NETWORK_TESTS=1 bo'lmasa o'tkaziladi"),
]


def test_real_youtube_search():
    from app.core.providers import PROVIDERS

    items = PROVIDERS["youtube"].search("plumbing repair tutorial", 5)
    assert items and all(i["url"].startswith("https://www.youtube.com/watch") for i in items)


def test_real_dailymotion_search():
    from app.core.providers import PROVIDERS

    items = PROVIDERS["dailymotion"].search("woodworking", 5)
    assert items and items[0]["title"]


def test_real_clip(tmp_path):
    from app.core import media_service

    res = media_service.process_media("net-test", "https://www.youtube.com/watch?v=jNQXAC9IVRw", kind="clip",
                                      start=3, end=8)
    assert res.duration == pytest.approx(5, abs=0.3)
    assert res.size > 10_000
