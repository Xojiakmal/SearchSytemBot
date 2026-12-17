"""Kiritilgan ma'lumotlarni tekshirish: havolalar va vaqt oraliqlari.

Qo'llab-quvvatlanadigan vaqt formatlari:
  1:20-2:35 | 00:01:20 - 00:02:35 | 80-155 | 1m20s-2m35s | 1h2m-1h3m10s
  1:20 2:35 | 1:20 dan 2:35 gacha | 1:20 → 2:35 | 1:20-end (oxirigacha)
Bir nechta oraliq vergul, nuqta-vergul yoki yangi qator bilan ajratiladi:
  1:00-1:30, 2:00-2:45
"""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from app.core.errors import (
    ClipTooLongError,
    ForbiddenUrlError,
    InvalidTimeRangeError,
    InvalidUrlError,
    RangeOutOfBoundsError,
)

URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.I)
_END_WORDS = {"end", "oxiri", "oxirigacha", "oxirgacha", "конец", "до конца"}


@dataclass(frozen=True)
class TimeRange:
    start: float
    end: float | None  # None = video oxirigacha

    @property
    def duration(self) -> float | None:
        return None if self.end is None else self.end - self.start

    def resolve(self, video_duration: float | None) -> "TimeRange":
        """`end=None`ni video davomiyligi bilan almashtiradi va chegaralarni tekshiradi."""
        end = self.end
        if video_duration:
            if self.start >= video_duration:
                raise RangeOutOfBoundsError(
                    f"Boshlanish vaqti ({format_ts(self.start)}) video davomiyligidan "
                    f"({format_ts(video_duration)}) katta yoki teng."
                )
            if end is None or end > video_duration:
                end = float(video_duration)
        elif end is None:
            raise InvalidTimeRangeError("Video davomiyligi noma'lum, shuning uchun tugash vaqtini aniq kiriting.")
        return TimeRange(self.start, end)

    def label(self) -> str:
        return f"{format_ts(self.start)}-{format_ts(self.end) if self.end is not None else 'end'}"


def format_ts(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ---------------------------------------------------------------- vaqt
_COLON_RE = re.compile(r"^(\d+):(\d{1,2})(?::(\d{1,2}))?(?:[.,](\d{1,3}))?$")
_NUM_RE = re.compile(r"^\d+(?:[.,]\d{1,3})?$")
_HMS_RE = re.compile(r"^(?:(\d+)h)?(?:(\d+)m(?:in)?)?(?:(\d+(?:[.,]\d+)?)s(?:ec)?)?$")


def parse_timestamp(token: str) -> float:
    t = token.strip().lower()
    if not t:
        raise InvalidTimeRangeError()
    m = _COLON_RE.match(t)
    if m:
        a, b, c, frac = m.groups()
        if c is None:  # mm:ss
            hours, minutes, secs = 0, int(a), int(b)
        else:  # hh:mm:ss
            hours, minutes, secs = int(a), int(b), int(c)
            if minutes >= 60:
                raise InvalidTimeRangeError(f"Noto'g'ri vaqt: {token} (daqiqa 60 dan kichik bo'lishi kerak)")
        if secs >= 60:
            raise InvalidTimeRangeError(f"Noto'g'ri vaqt: {token} (soniya 60 dan kichik bo'lishi kerak)")
        value = hours * 3600 + minutes * 60 + secs
        if frac:
            value += int(frac) / (10 ** len(frac))
        return float(value)
    if _NUM_RE.match(t):
        return float(t.replace(",", "."))
    m = _HMS_RE.match(t)
    if m and any(m.groups()):
        h, mi, s = m.groups()
        return int(h or 0) * 3600 + int(mi or 0) * 60 + float((s or "0").replace(",", "."))
    raise InvalidTimeRangeError(f"Vaqtni tushunmadim: «{token}». Misol: 1:20-2:35")


def _normalize_chunk(chunk: str) -> str:
    c = chunk.lower().strip()
    for arrow in ("–", "—", "→", "->", "=>", "~"):
        c = c.replace(arrow, "-")
    c = re.sub(r"\b(dan|to|до|from|с|gacha|oraliq|oralig'i|vaqt)\b", lambda m: "-" if m.group(1) in ("dan", "to", "до") else " ", c)
    c = re.sub(r"\s*-\s*", "-", c)
    c = re.sub(r"-+", "-", c)
    return c.strip(" -") if not c.strip().endswith("-") else c.strip()


def parse_time_range(text: str) -> TimeRange:
    chunk = _normalize_chunk(text)
    if not chunk:
        raise InvalidTimeRangeError()
    open_ended = chunk.endswith("-")
    tokens = [t for t in re.split(r"-|\s+", chunk) if t]
    if len(tokens) == 1 and open_ended:
        tokens.append("end")
    if len(tokens) != 2:
        raise InvalidTimeRangeError()
    start = parse_timestamp(tokens[0])
    end = None if tokens[1] in _END_WORDS else parse_timestamp(tokens[1])
    if end is not None and end <= start:
        raise InvalidTimeRangeError(
            f"Tugash vaqti ({format_ts(end)}) boshlanish vaqtidan ({format_ts(start)}) katta bo'lishi kerak."
        )
    return TimeRange(start, end)


def parse_time_ranges(text: str, *, max_ranges: int = 10, max_clip_seconds: int | None = None) -> list[TimeRange]:
    chunks = [c for c in re.split(r"[,;\n]+", text or "") if c.strip()]
    if not chunks:
        raise InvalidTimeRangeError()
    if len(chunks) > max_ranges:
        raise InvalidTimeRangeError(f"Bir so'rovda ko'pi bilan {max_ranges} ta oraliq kiritish mumkin.")
    ranges = [parse_time_range(c) for c in chunks]
    if max_clip_seconds:
        for r in ranges:
            check_clip_length(r, max_clip_seconds)
    return ranges


def check_clip_length(r: TimeRange, max_clip_seconds: int) -> None:
    if r.duration is not None and r.duration > max_clip_seconds:
        raise ClipTooLongError(
            f"Kesiladigan qism {format_ts(r.duration)} — ruxsat etilgan maksimum {format_ts(max_clip_seconds)}."
        )


def looks_like_time_range(text: str) -> bool:
    try:
        parse_time_ranges(text)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- havola
def extract_urls(text: str) -> list[str]:
    urls = []
    for raw in URL_RE.findall(text or ""):
        url = raw.rstrip(").,;!?»”'")
        if url.lower().startswith("www."):
            url = "https://" + url
        urls.append(url)
    return urls


def _ip_is_forbidden(ip: ipaddress._BaseAddress) -> bool:
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or (isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None and _ip_is_forbidden(ip.ipv4_mapped))
    )


def validate_url(url: str, *, resolve_dns: bool = True) -> str:
    """Havolani tekshiradi va normallashtirilgan ko'rinishini qaytaradi.

    SSRF himoyasi: lokal/ichki tarmoq manzillariga (127.0.0.1, 10.x, 192.168.x, ...) so'rov yuborilmaydi.
    """
    if not url or len(url) > 2048:
        raise InvalidUrlError()
    url = url.strip()
    if url.lower().startswith("www."):
        url = "https://" + url
    try:
        parts = urlsplit(url)
    except ValueError as e:
        raise InvalidUrlError(detail=str(e)) from e
    if parts.scheme.lower() not in ("http", "https"):
        raise InvalidUrlError("Faqat http:// yoki https:// havolalar qabul qilinadi.")
    host = (parts.hostname or "").strip(".").lower()
    if not host or (" " in host):
        raise InvalidUrlError()
    if parts.username or parts.password:
        raise ForbiddenUrlError("Havolada login/parol bo'lmasligi kerak.")
    if host in ("localhost",) or host.endswith((".localhost", ".local", ".internal")):
        raise ForbiddenUrlError()

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if _ip_is_forbidden(literal):
            raise ForbiddenUrlError()
    else:
        if "." not in host:
            raise InvalidUrlError()
        if resolve_dns:
            try:
                infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
            except (socket.gaierror, UnicodeError) as e:
                raise InvalidUrlError(f"«{host}» domeni topilmadi. Havolani tekshiring.", detail=str(e)) from e
            for info in infos:
                ip = ipaddress.ip_address(info[4][0].split("%")[0])
                if _ip_is_forbidden(ip):
                    raise ForbiddenUrlError()

    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", parts.query, ""))


def is_url(text: str) -> bool:
    return bool(extract_urls(text))


@dataclass
class ParsedRequest:
    url: str | None
    ranges: list[TimeRange]
    rest: str


def parse_user_message(text: str, *, max_ranges: int = 10) -> ParsedRequest:
    """Erkin matndan havola va (bo'lsa) vaqt oraliqlarini ajratib oladi.

    Misol: "https://youtu.be/abc 1:20-2:35, 3:00-3:10"
    """
    urls = extract_urls(text)
    url = urls[0] if urls else None
    rest = text or ""
    for raw in URL_RE.findall(rest):
        rest = rest.replace(raw, " ")
    rest = rest.strip()
    ranges: list[TimeRange] = []
    if url and rest and re.search(r"\d", rest):
        ranges = parse_time_ranges(rest, max_ranges=max_ranges)
    return ParsedRequest(url=url, ranges=ranges, rest=rest)
