"""Videolarni sifat va dolzarblik bo'yicha baholash.

Yakuniy ball (0..100) quyidagilardan tuziladi:
  relevance   35% — sarlavha/tavsifning so'rov bilan mosligi + platformadagi o'rni
  popularity  25% — ko'rishlar soni (logarifmik)
  engagement  12% — layk / ko'rish nisbati
  duration    12% — ma'lumotli video uchun mos davomiylik (2–40 daqiqa eng yaxshi)
  resolution   8% — tasvir sifati (720p/1080p)
  recency      8% — yangiligi
  + bir nechta til/so'rovda topilgan bo'lsa bonus
"""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Iterable

WEIGHTS = {"relevance": 0.35, "popularity": 0.25, "engagement": 0.12, "duration": 0.12, "resolution": 0.08, "recency": 0.08}

_CJK_RE = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯]")
_WORD_RE = re.compile(r"[\w']+", re.UNICODE)
_STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "for", "on", "how", "with", "by", "is", "va", "uchun",
         "и", "в", "на", "для", "как", "der", "die", "das", "und", "de", "la", "el", "y", "en"}


def _tokens(text: str) -> set[str]:
    text = unicodedata.normalize("NFKC", (text or "").lower())
    toks: set[str] = set()
    for w in _WORD_RE.findall(text):
        if _CJK_RE.search(w):
            chars = [ch for ch in w if _CJK_RE.match(ch)]
            toks.update(chars[i] + chars[i + 1] for i in range(len(chars) - 1))  # CJK: bigramlar
            if len(chars) == 1:
                toks.add(chars[0])
        elif len(w) > 1 and w not in _STOP:
            toks.add(w[:6] if len(w) > 6 else w)  # oddiy "stemming": so'z boshi
    return toks


def text_relevance(query: str, title: str, description: str | None = None) -> float:
    q = _tokens(query)
    if not q:
        return 0.0
    t = _tokens(title)
    d = _tokens((description or "")[:500])
    in_title = len(q & t) / len(q)
    in_desc = len(q & d) / len(q)
    return min(1.0, in_title * 0.85 + in_desc * 0.25)


def _popularity(views: int | None) -> float:
    if views is None:
        return 0.35
    return min(1.0, math.log10(views + 1) / 7.0)  # 10M ko'rish => 1.0


def _engagement(likes: int | None, views: int | None) -> float:
    if likes is None or not views:
        return 0.5
    return min(1.0, (likes / views) / 0.04)  # 4% layk nisbati — a'lo


def _duration_fit(seconds: float | None) -> float:
    if seconds is None:
        return 0.4
    if seconds < 30:
        return 0.2
    if seconds < 90:
        return 0.5
    if seconds < 120:
        return 0.75
    if seconds <= 40 * 60:
        return 1.0
    if seconds <= 90 * 60:
        return 0.8
    return 0.5


def _resolution(height: int | None) -> float:
    if height is None:
        return 0.6
    if height >= 1080:
        return 1.0
    if height >= 720:
        return 0.85
    if height >= 480:
        return 0.6
    return 0.35


def _recency(upload_date: str | None, now: datetime) -> float:
    if not upload_date:
        return 0.7
    try:
        dt = datetime.strptime(upload_date[:8], "%Y%m%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return 0.7
    years = (now - dt).days / 365.25
    if years < 1:
        return 1.0
    if years < 3:
        return 0.85
    if years < 6:
        return 0.7
    return 0.55


def score_candidate(c: dict[str, Any], *, now: datetime | None = None, results_per_query: int = 10) -> tuple[float, dict]:
    now = now or datetime.now(timezone.utc)
    queries = c.get("matched_queries") or [c.get("query_text") or ""]
    overlap = max((text_relevance(q, c.get("title") or "", c.get("description")) for q in queries), default=0.0)
    pos = c.get("position")
    prior = 1.0 - min(pos, results_per_query) / max(1, results_per_query) if pos is not None else 0.5
    relevance = 0.6 * overlap + 0.4 * prior
    parts = {
        "relevance": relevance,
        "popularity": _popularity(c.get("view_count")),
        "engagement": _engagement(c.get("like_count"), c.get("view_count")),
        "duration": _duration_fit(c.get("duration")),
        "resolution": _resolution(c.get("height")),
        "recency": _recency(c.get("upload_date"), now),
    }
    total = sum(WEIGHTS[k] * v for k, v in parts.items())
    hits = int(c.get("hits") or 1)
    bonus = min(0.15, 0.05 * (hits - 1))
    total = min(1.0, total + bonus)
    details = {k: round(v, 3) for k, v in parts.items()}
    details["multi_query_bonus"] = round(bonus, 3)
    return round(total * 100, 2), details


def rank_candidates(candidates: Iterable[dict[str, Any]], *, min_views: int = 0, limit: int | None = None,
                    results_per_query: int = 10) -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    ranked = []
    for c in candidates:
        if c.get("is_live"):
            continue
        if not (c.get("title") or "").strip():
            continue
        if min_views and c.get("view_count") is not None and c["view_count"] < min_views:
            continue
        score, details = score_candidate(c, now=now, results_per_query=results_per_query)
        ranked.append({**c, "score": score, "score_details": details})
    ranked.sort(key=lambda x: x["score"], reverse=True)
    # Bir xil sarlavhali qayta yuklashlarni (re-upload) olib tashlaymiz
    seen_titles: set[str] = set()
    unique = []
    for c in ranked:
        key = re.sub(r"\W+", "", (c.get("title") or "").lower())[:60]
        if key and key in seen_titles:
            continue
        seen_titles.add(key)
        unique.append(c)
    return unique[:limit] if limit else unique
