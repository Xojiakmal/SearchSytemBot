"""Video platformalarida qidiruv provayderlari.

Har bir provayder natijani yagona "nomzod" (candidate) lug'atiga keltiradi:
  platform, external_id, url, title, description, channel, duration, view_count,
  like_count, upload_date (YYYYMMDD), thumbnail, height, needs_enrich, position
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

import httpx

from app.config import get_settings
from app.core import ytdlp_client
from app.core.proxy import get_proxy_pool, random_user_agent

log = logging.getLogger(__name__)


def _best_thumb(entry: dict[str, Any]) -> str | None:
    if entry.get("thumbnail"):
        return entry["thumbnail"]
    thumbs = entry.get("thumbnails") or []
    if thumbs:
        return (thumbs[-1] or {}).get("url")
    return None


def _int(v) -> int | None:
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _float(v) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


class Provider:
    name = "base"
    # Qaysi tillardagi so'rovlar shu platformada mazmunli (None = barcha tillar)
    languages: set[str] | None = None

    def supports_lang(self, lang: str) -> bool:
        return self.languages is None or lang in self.languages

    def search(self, query: str, limit: int) -> list[dict[str, Any]]:  # pragma: no cover - interfeys
        raise NotImplementedError


class YouTubeProvider(Provider):
    name = "youtube"

    def search(self, query, limit):
        out = []
        for i, e in enumerate(ytdlp_client.flat_search(f"ytsearch{limit}:{query}")):
            vid = e.get("id")
            if not vid or e.get("live_status") in ("is_live", "is_upcoming"):
                continue
            out.append({
                "platform": self.name,
                "external_id": vid,
                "url": f"https://www.youtube.com/watch?v={vid}",
                "title": e.get("title") or "",
                "description": e.get("description"),
                "channel": e.get("channel") or e.get("uploader"),
                "duration": _float(e.get("duration")),
                "view_count": _int(e.get("view_count")),
                "like_count": None,
                "upload_date": None,
                "thumbnail": _best_thumb(e),
                "height": None,
                "needs_enrich": False,
                "position": i,
            })
        return out


class BilibiliProvider(Provider):
    name = "bilibili"
    languages = {"zh", "ja"}

    def search(self, query, limit):
        out = []
        for i, e in enumerate(ytdlp_client.flat_search(f"bilisearch{limit}:{query}")):
            url = (e.get("url") or "").replace("http://", "https://").split("?", 1)[0]
            # Pullik kurslar (cheese) va litsenziyali seriallar (bangumi) yuklab bo'lmaydi
            if not url or "/cheese/" in url or "/bangumi/" in url:
                continue
            ext = e.get("id") or url.rstrip("/").rsplit("/", 1)[-1]
            if not ext:
                continue
            out.append({
                "platform": self.name, "external_id": ext, "url": url, "title": e.get("title") or "",
                "description": None, "channel": None, "duration": _float(e.get("duration")),
                "view_count": _int(e.get("view_count")), "like_count": None, "upload_date": None,
                "thumbnail": _best_thumb(e), "height": None, "needs_enrich": True, "position": i,
            })
        return out


class NiconicoProvider(Provider):
    name = "niconico"
    languages = {"ja"}

    def search(self, query, limit):
        out = []
        for i, e in enumerate(ytdlp_client.flat_search(f"nicosearch{limit}:{query}", timeout=10)):
            ext = e.get("id") or (e.get("url") or "").rstrip("/").rsplit("/", 1)[-1]
            if not ext:
                continue
            out.append({
                "platform": self.name, "external_id": ext, "url": f"https://www.nicovideo.jp/watch/{ext}",
                "title": e.get("title") or "", "description": None, "channel": e.get("uploader"),
                "duration": _float(e.get("duration")), "view_count": _int(e.get("view_count")),
                "like_count": None, "upload_date": None, "thumbnail": _best_thumb(e), "height": None,
                "needs_enrich": not e.get("title"), "position": i,
            })
        return out


def _http_get_json(url: str, params: dict[str, Any], timeout: float) -> Any:
    s = get_settings()
    pool = get_proxy_pool()
    proxy = pool.get()
    headers = {"User-Agent": random_user_agent() if s.rotate_user_agent else "SearchingSystem/1.0",
               "Accept": "application/json"}
    try:
        with httpx.Client(proxy=proxy, timeout=timeout, headers=headers, follow_redirects=True) as client:
            r = client.get(url, params=params)
            if r.status_code in (403, 429):
                pool.report_failure(proxy, hard=True)
            r.raise_for_status()
            pool.report_success(proxy)
            return r.json()
    except httpx.HTTPError:
        pool.report_failure(proxy)
        raise


_DM_NAMED = {"hq": 480, "sd": 360, "ld": 240, "l2": 240, "l1": 144}


def _dailymotion_height(formats: list) -> int | None:
    """Dailymotion format nomlari: hd1080, hd720, hq, sd, ld ..."""
    heights = []
    for f in formats:
        f = str(f).lower()
        m = re.search(r"(\d{3,4})$", f)
        if m:
            heights.append(int(m.group(1)))
        elif f in _DM_NAMED:
            heights.append(_DM_NAMED[f])
    return max(heights) if heights else None


class DailymotionProvider(Provider):
    name = "dailymotion"
    languages = {"en", "fr", "es", "de", "tr", "ru", "it", "pt", "ar", "uz"}
    API = "https://api.dailymotion.com/videos"

    def search(self, query, limit):
        data = _http_get_json(self.API, {
            "search": query, "limit": limit, "sort": "relevance",
            "fields": "id,title,description,duration,views_total,likes_total,owner.screenname,url,"
                      "thumbnail_360_url,language,created_time,available_formats",
        }, timeout=get_settings().search_query_timeout)
        out = []
        for i, e in enumerate((data or {}).get("list") or []):
            created = e.get("created_time")
            height = _dailymotion_height(e.get("available_formats") or [])
            out.append({
                "platform": self.name, "external_id": e.get("id"), "url": e.get("url") or f"https://www.dailymotion.com/video/{e.get('id')}",
                "title": e.get("title") or "", "description": e.get("description"),
                "channel": e.get("owner.screenname"), "duration": _float(e.get("duration")),
                "view_count": _int(e.get("views_total")), "like_count": _int(e.get("likes_total")),
                "upload_date": datetime.fromtimestamp(created, tz=timezone.utc).strftime("%Y%m%d") if created else None,
                "thumbnail": e.get("thumbnail_360_url"), "height": height, "language": e.get("language"),
                "needs_enrich": False, "position": i,
            })
        return out


class PeerTubeProvider(Provider):
    """SepiaSearch — PeerTube federatsiyasidagi barcha instansiyalar bo'yicha global qidiruv."""

    name = "peertube"
    languages = {"en", "de", "fr", "es", "ru", "it", "pt"}
    API = "https://sepiasearch.org/api/v1/search/videos"

    def search(self, query, limit):
        data = _http_get_json(self.API, {"search": query, "count": limit, "sort": "-match"},
                              timeout=get_settings().search_query_timeout)
        out = []
        for i, e in enumerate((data or {}).get("data") or []):
            url = e.get("url")
            if not url:
                continue
            published = (e.get("publishedAt") or "")[:10].replace("-", "")
            channel = (e.get("channel") or {}).get("displayName") or (e.get("account") or {}).get("displayName")
            out.append({
                "platform": self.name, "external_id": e.get("uuid") or url, "url": url,
                "title": e.get("name") or "", "description": e.get("description"), "channel": channel,
                "duration": _float(e.get("duration")), "view_count": _int(e.get("views")),
                "like_count": _int(e.get("likes")), "upload_date": published or None,
                "thumbnail": e.get("thumbnailUrl") or e.get("previewUrl"), "height": None,
                "language": ((e.get("language") or {}).get("id")), "needs_enrich": False, "position": i,
            })
        return out


PROVIDERS: dict[str, Provider] = {
    p.name: p for p in (YouTubeProvider(), BilibiliProvider(), NiconicoProvider(), DailymotionProvider(), PeerTubeProvider())
}


def enrich_candidate(c: dict[str, Any]) -> dict[str, Any]:
    """To'liq ma'lumot (layklar, sifat, sana...) olish uchun videoning sahifasini o'qiydi."""
    def _do(opts):
        import yt_dlp

        opts = {**opts, "skip_download": True, "socket_timeout": 15}
        with yt_dlp.YoutubeDL(opts) as ydl:
            return ydl.extract_info(c["url"], download=False)

    info = ytdlp_client.run_with_rotation(_do, attempts=1, what=f"enrich {c['url']}")
    if not info:
        return c
    c = dict(c)
    for src, dst in (("title", "title"), ("channel", "channel"), ("uploader", "channel"), ("duration", "duration"),
                     ("view_count", "view_count"), ("like_count", "like_count"), ("upload_date", "upload_date"),
                     ("height", "height"), ("thumbnail", "thumbnail"), ("language", "language")):
        val = info.get(src)
        if val not in (None, "") and not c.get(dst):
            c[dst] = val
    if info.get("description") and not c.get("description"):
        c["description"] = info["description"][:1500]
    if info.get("live_status") in ("is_live", "is_upcoming"):
        c["is_live"] = True
    c["needs_enrich"] = False
    c["enriched"] = True
    return c
