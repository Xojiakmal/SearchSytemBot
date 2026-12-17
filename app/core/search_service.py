"""Ko'p platformali, ko'p tilli video qidiruv.

Oqim:
  mavzu -> QueryPlan (tillar bo'yicha so'rovlar) -> [til x platforma] parallel qidiruv
  -> birlashtirish va dublikatlarni olib tashlash -> eng yaxshilarini boyitish (layk, sifat, sana)
  -> baholash (ranking) -> natija
"""

from __future__ import annotations

import hashlib
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from dataclasses import dataclass, field
from typing import Any

from app.config import get_settings
from app.core.cache import cache_get_json, cache_set_json
from app.core.errors import AppError, SearchFailedError
from app.core.providers import PROVIDERS, enrich_candidate
from app.core.query_expander import QueryPlan, build_query_plan
from app.core.ranking import rank_candidates

log = logging.getLogger(__name__)


@dataclass
class SearchOutcome:
    plan: QueryPlan
    results: list[dict[str, Any]]
    provider_stats: dict[str, dict[str, Any]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    elapsed: float = 0.0
    candidates_total: int = 0


def _cached_provider_search(platform: str, query: str, lang: str, limit: int) -> list[dict[str, Any]]:
    s = get_settings()
    key = "srch:" + hashlib.sha1(f"{platform}|{lang}|{query.lower()}|{limit}".encode()).hexdigest()
    cached = cache_get_json(key)
    if cached is not None:
        return cached
    results = PROVIDERS[platform].search(query, limit)
    cache_set_json(key, results, s.search_cache_ttl)
    return results


def run_search(
    topic: str,
    *,
    languages: list[str] | None = None,
    platforms: list[str] | None = None,
    limit: int | None = None,
    direction=None,
    use_llm: bool = True,
    enrich: bool = True,
) -> SearchOutcome:
    s = get_settings()
    started = time.monotonic()
    platforms = [p for p in (platforms or s.search_platforms) if p in PROVIDERS]
    if not platforms:
        raise SearchFailedError("Qidiruv uchun platforma tanlanmagan.")
    plan = build_query_plan(topic, languages, direction=direction, use_llm=use_llm)
    per_query = s.search_results_per_query

    tasks: list[tuple[str, Any]] = []
    for q in plan.queries:
        for p in platforms:
            if PROVIDERS[p].supports_lang(q.lang):
                tasks.append((p, q))
    log.info("Qidiruv '%s': %d so'rov x platforma (%s)", topic, len(tasks), ",".join(platforms))

    stats: dict[str, dict[str, Any]] = {p: {"queries": 0, "ok": 0, "failed": 0, "results": 0} for p in platforms}
    errors: list[str] = []
    merged: dict[tuple[str, str], dict[str, Any]] = {}

    ex = ThreadPoolExecutor(max_workers=min(12, max(1, len(tasks))), thread_name_prefix="search")
    futures = {ex.submit(_cached_provider_search, p, q.text, q.lang, per_query): (p, q) for p, q in tasks}
    deadline = s.search_query_timeout * 2
    try:
        for fut in as_completed(futures, timeout=deadline):
            p, q = futures[fut]
            stats[p]["queries"] += 1
            try:
                items = fut.result()
            except AppError as e:
                stats[p]["failed"] += 1
                errors.append(f"{p}/{q.lang}: {e.code}")
                continue
            except Exception as e:
                stats[p]["failed"] += 1
                errors.append(f"{p}/{q.lang}: {type(e).__name__}")
                log.debug("Provayder xatosi %s/%s: %s", p, q.lang, e)
                continue
            stats[p]["ok"] += 1
            stats[p]["results"] += len(items)
            for item in items:
                key = (item["platform"], str(item["external_id"]))
                if key in merged:
                    m = merged[key]
                    m["hits"] += 1
                    m["matched_queries"].append(q.text)
                    m["position"] = min(m.get("position") or 0, item.get("position") or 0)
                    for k, v in item.items():
                        if m.get(k) in (None, "") and v not in (None, ""):
                            m[k] = v
                else:
                    merged[key] = {**item, "hits": 1, "matched_queries": [q.text], "query_lang": q.lang,
                                   "query_text": q.text, "language": item.get("language") or q.lang}
    except TimeoutError:
        pending = sum(1 for f in futures if not f.done())
        errors.append(f"timeout: {pending} so'rov javob bermadi")
        log.warning("Qidiruv: %d ta so'rov vaqtida javob bermadi", pending)
    finally:
        ex.shutdown(wait=False, cancel_futures=True)

    candidates = list(merged.values())
    if not candidates:
        if all(st["ok"] == 0 for st in stats.values()):
            raise SearchFailedError(detail="; ".join(errors[:10]))
        return SearchOutcome(plan, [], stats, errors, time.monotonic() - started, 0)

    if enrich and s.search_enrich_top > 0:
        candidates = _enrich(candidates, s.search_enrich_top, per_query)

    ranked = rank_candidates(candidates, min_views=s.search_min_views, limit=limit or s.search_return_top,
                             results_per_query=per_query)
    elapsed = time.monotonic() - started
    log.info("Qidiruv '%s' tugadi: %d nomzod -> %d natija, %.1fs", topic, len(candidates), len(ranked), elapsed)
    return SearchOutcome(plan, ranked, stats, errors, elapsed, len(candidates))


def _enrich(candidates: list[dict[str, Any]], top: int, per_query: int) -> list[dict[str, Any]]:
    """Metadata yetishmaydiganlarni (masalan, Bilibili) va eng istiqbolli nomzodlarni to'liq o'qiydi."""
    must = [c for c in candidates if c.get("needs_enrich")]
    prelim = rank_candidates([c for c in candidates if not c.get("needs_enrich")], results_per_query=per_query)
    wanted_keys = {(c["platform"], str(c["external_id"])) for c in prelim[:top] if c.get("like_count") is None}
    to_enrich = must[: top * 2] + [c for c in candidates if (c["platform"], str(c["external_id"])) in wanted_keys]
    if not to_enrich:
        return candidates
    by_key = {(c["platform"], str(c["external_id"])): c for c in candidates}
    ex = ThreadPoolExecutor(max_workers=min(8, len(to_enrich)), thread_name_prefix="enrich")
    futs = {ex.submit(enrich_candidate, c): (c["platform"], str(c["external_id"])) for c in to_enrich}
    try:
        done, _ = wait(futs, timeout=get_settings().search_query_timeout * 1.5)
        for f in done:
            key = futs[f]
            try:
                by_key[key] = f.result()
            except Exception as e:
                log.debug("Boyitish xatosi %s: %s", key, e)
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return list(by_key.values())
