import pytest

from app.core.errors import (
    AgeRestrictedError,
    DownloadFailedError,
    FormatUnavailableError,
    GeoBlockedError,
    LiveStreamError,
    NetworkError,
    PrivateVideoError,
    SourceBlockedError,
    UnsupportedSiteError,
    VideoUnavailableError,
    classify_ytdlp_error,
)
from app.core.proxy import ProxyPool, mask_proxy
from app.core.ranking import rank_candidates, score_candidate, text_relevance


@pytest.mark.parametrize("msg,cls", [
    ("ERROR: Unsupported URL: https://example.com", UnsupportedSiteError),
    ("ERROR: [youtube] abc: Private video. Sign in if you've been granted access", PrivateVideoError),
    ("ERROR: [youtube] abc: Video unavailable. This video has been removed by the uploader", VideoUnavailableError),
    ("ERROR: [youtube] abc: Sign in to confirm your age. This video may be inappropriate for some users.", AgeRestrictedError),
    ("ERROR: [youtube] abc: Sign in to confirm you’re not a bot", SourceBlockedError),
    ("ERROR: unable to download video data: HTTP Error 429: Too Many Requests", SourceBlockedError),
    ("ERROR: [youtube] abc: The uploader has not made this video available in your country", GeoBlockedError),
    ("ERROR: [youtube] abc: This live event will begin in 3 hours.", LiveStreamError),
    ("ERROR: [youtube] abc: Requested format is not available", FormatUnavailableError),
    ("ERROR: Unable to download webpage: <urlopen error timed out>", NetworkError),
    ("ERROR: something strange happened", DownloadFailedError),
])
def test_classify_ytdlp_error(msg, cls):
    err = classify_ytdlp_error(msg)
    assert isinstance(err, cls)
    assert err.user_message  # foydalanuvchi uchun aniq xabar bor


def test_retryable_flags():
    assert classify_ytdlp_error("HTTP Error 429").retryable
    assert not classify_ytdlp_error("Private video").retryable


def test_text_relevance_multilingual():
    assert text_relevance("plumbing repair", "Easy Plumbing Repair Tips") > 0.8
    assert text_relevance("plumbing repair", "Cute cats compilation") == 0
    assert text_relevance("水管 维修", "家庭水管维修教程") > 0.5  # CJK bigramlar


def test_ranking_prefers_quality():
    good = {"platform": "youtube", "external_id": "1", "title": "Plumbing repair tutorial", "view_count": 2_000_000,
            "like_count": 60_000, "duration": 600, "height": 1080, "upload_date": "20260101", "position": 0,
            "query_text": "plumbing repair"}
    weak = {"platform": "youtube", "external_id": "2", "title": "plumbing", "view_count": 120, "like_count": 1,
            "duration": 15, "height": 360, "upload_date": "20120101", "position": 7, "query_text": "plumbing repair"}
    s_good, details = score_candidate(good)
    s_weak, _ = score_candidate(weak)
    assert s_good > s_weak
    assert 0 <= s_weak <= 100 and 0 <= s_good <= 100
    assert set(details) >= {"relevance", "popularity", "engagement", "duration", "resolution", "recency"}


def test_rank_candidates_filters_and_dedupes():
    base = {"platform": "youtube", "duration": 300, "query_text": "repair", "position": 0}
    cands = [
        {**base, "external_id": "1", "title": "Repair guide", "view_count": 5000},
        {**base, "external_id": "2", "title": "Repair  guide!", "view_count": 100},   # dublikat sarlavha
        {**base, "external_id": "3", "title": "", "view_count": 10},                  # sarlavhasiz
        {**base, "external_id": "4", "title": "Live repair", "is_live": True},        # jonli efir
        {**base, "external_id": "5", "title": "Repair with low views", "view_count": 3},
    ]
    ranked = rank_candidates(cands, min_views=50)
    ids = [c["external_id"] for c in ranked]
    assert ids == ["1"]


def test_multi_query_bonus():
    c = {"platform": "youtube", "external_id": "1", "title": "x", "query_text": "x", "position": 0}
    s1, _ = score_candidate({**c, "hits": 1})
    s3, d3 = score_candidate({**c, "hits": 3})
    assert s3 > s1 and d3["multi_query_bonus"] == 0.1


def test_proxy_pool_rotation_and_cooldown():
    pool = ProxyPool(["http://a:1", "http://b:2", "http://c:3"], fail_threshold=2, cooldown=60)
    seen = {pool.get() for _ in range(6)}
    assert seen == {"http://a:1", "http://b:2", "http://c:3"}
    pool.report_failure("http://a:1")
    pool.report_failure("http://a:1")  # chegaraga yetdi -> sovutiladi
    picks = {pool.get() for _ in range(10)}
    assert "http://a:1" not in picks
    pool.report_failure("http://b:2", hard=True)  # 429/403 -> darhol sovutiladi
    assert {pool.get() for _ in range(5)} == {"http://c:3"}
    pool.report_success("http://a:1")
    assert "http://a:1" in {pool.get() for _ in range(6)}


def test_proxy_pool_disabled_and_all_cooling():
    assert ProxyPool([]).get() is None
    pool = ProxyPool(["http://a:1"], fail_threshold=1)
    pool.report_failure("http://a:1")
    assert pool.get() == "http://a:1"  # hammasi sovutilsa ham to'xtab qolmaydi


def test_mask_proxy():
    assert mask_proxy("http://user:secret@1.2.3.4:8080") == "http://user:***@1.2.3.4:8080"
    assert mask_proxy("socks5://1.2.3.4:1080") == "socks5://1.2.3.4:1080"
