import pytest

from app.core.errors import (
    ClipTooLongError,
    ForbiddenUrlError,
    InvalidTimeRangeError,
    InvalidUrlError,
    RangeOutOfBoundsError,
)
from app.core.validators import (
    TimeRange,
    extract_urls,
    format_ts,
    parse_time_range,
    parse_time_ranges,
    parse_timestamp,
    parse_user_message,
    validate_url,
)


@pytest.mark.parametrize("token,expected", [
    ("80", 80), ("1:20", 80), ("01:20", 80), ("1:02:03", 3723), ("00:00:05.5", 5.5), ("1m20s", 80),
    ("1h2m3s", 3723), ("90s", 90), ("2m", 120), ("1,5", 1.5), ("10:00", 600),
])
def test_parse_timestamp(token, expected):
    assert parse_timestamp(token) == pytest.approx(expected)


@pytest.mark.parametrize("bad", ["", "abc", "1:75", "1:61:00", "--", "1:2:3:4"])
def test_parse_timestamp_invalid(bad):
    with pytest.raises(InvalidTimeRangeError):
        parse_timestamp(bad)


@pytest.mark.parametrize("text,start,end", [
    ("1:20-2:35", 80, 155),
    ("1:20 - 2:35", 80, 155),
    ("00:01:20-00:02:35", 80, 155),
    ("80-155", 80, 155),
    ("1m20s-2m35s", 80, 155),
    ("1:20 2:35", 80, 155),
    ("1:20 dan 2:35 gacha", 80, 155),
    ("1:20 → 2:35", 80, 155),
    ("1:20–2:35", 80, 155),
    ("1:20 to 2:35", 80, 155),
    ("5:00-end", 300, None),
    ("5:00-oxiri", 300, None),
    ("5:00-", 300, None),
])
def test_parse_time_range_formats(text, start, end):
    r = parse_time_range(text)
    assert r.start == start
    assert r.end == end


def test_end_before_start_rejected():
    with pytest.raises(InvalidTimeRangeError):
        parse_time_range("2:00-1:00")
    with pytest.raises(InvalidTimeRangeError):
        parse_time_range("1:00-1:00")


def test_multiple_ranges_and_limits():
    rs = parse_time_ranges("0:10-0:40, 2:00-2:30; 3:00-3:05\n4:00-4:10")
    assert [(r.start, r.end) for r in rs] == [(10, 40), (120, 150), (180, 185), (240, 250)]
    with pytest.raises(InvalidTimeRangeError):
        parse_time_ranges(", ".join(["0:01-0:02"] * 11), max_ranges=10)
    with pytest.raises(ClipTooLongError):
        parse_time_ranges("0:00-40:00", max_clip_seconds=30 * 60)


def test_time_range_resolve():
    assert TimeRange(10, None).resolve(100) == TimeRange(10, 100.0)
    assert TimeRange(10, 500).resolve(100) == TimeRange(10, 100.0)  # oxiriga qisqartiriladi
    with pytest.raises(RangeOutOfBoundsError):
        TimeRange(150, 160).resolve(100)
    with pytest.raises(InvalidTimeRangeError):
        TimeRange(10, None).resolve(None)


def test_format_ts():
    assert format_ts(5) == "0:05"
    assert format_ts(80) == "1:20"
    assert format_ts(3723) == "1:02:03"


def test_extract_urls():
    assert extract_urls("ko'ring https://youtu.be/abc?t=5, rahmat") == ["https://youtu.be/abc?t=5"]
    assert extract_urls("www.youtube.com/watch?v=1") == ["https://www.youtube.com/watch?v=1"]
    assert extract_urls("havola yo'q") == []


def test_parse_user_message():
    p = parse_user_message("https://youtu.be/abc 1:20-2:35, 3:00-3:10")
    assert p.url == "https://youtu.be/abc"
    assert [(r.start, r.end) for r in p.ranges] == [(80, 155), (180, 190)]
    p2 = parse_user_message("https://youtu.be/abc")
    assert p2.ranges == []
    with pytest.raises(InvalidTimeRangeError):
        parse_user_message("https://youtu.be/abc 9:99-1:00")


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/video", "http://localhost:8000/x", "http://10.0.0.5/a", "http://192.168.1.1/",
    "http://[::1]/x", "http://169.254.169.254/latest/meta-data", "http://user:pass@example.com/",
    "http://0.0.0.0/", "http://service.internal/x",
])
def test_validate_url_blocks_internal(url):
    with pytest.raises(ForbiddenUrlError):
        validate_url(url, resolve_dns=False)


@pytest.mark.parametrize("url", ["ftp://example.com/a.mp4", "javascript:alert(1)", "notaurl", "https://", "file:///etc/passwd"])
def test_validate_url_invalid(url):
    with pytest.raises((InvalidUrlError, ForbiddenUrlError)):
        validate_url(url, resolve_dns=False)


def test_validate_url_ok():
    assert validate_url("https://www.YouTube.com/watch?v=abc", resolve_dns=False) == "https://www.youtube.com/watch?v=abc"
    assert validate_url("www.example.com/v", resolve_dns=False) == "https://www.example.com/v"
