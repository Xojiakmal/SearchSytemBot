"""So'rovni ko'p tilga kengaytirish.

Foydalanuvchi "ustachilik" yoki "layfxak" kabi mavzu yozadi. Tizim uni ingliz, rus, yapon,
xitoy, nemis... tillaridagi tabiiy qidiruv so'rovlariga aylantiradi, shunda butun internetdagi
platformalardan istalgan tildagi sifatli videolar topiladi.

Manbalar (ustuvorlik tartibida, natijalar birlashtiriladi):
  1. SQLite katalogidagi yo'nalish kalit so'zlari (agar mavzu katalogga mos kelsa)
  2. Claude (ANTHROPIC_API_KEY yoki `ant auth login` bo'lsa) — mavzuni tushunib, har tilga
     mos so'rov va kichik mavzular (subtopics) tuzadi
  3. Bepul tarjimon (deep-translator) — Claude mavjud bo'lmasa zaxira variant
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from app.config import get_settings
from app.core.cache import cache_get_json, cache_set_json

log = logging.getLogger(__name__)

LANG_NAMES = {
    "uz": "Uzbek", "en": "English", "ru": "Russian", "tr": "Turkish", "ja": "Japanese", "zh": "Chinese (Simplified)",
    "de": "German", "ko": "Korean", "es": "Spanish", "fr": "French", "ar": "Arabic", "hi": "Hindi",
    "pt": "Portuguese", "it": "Italian", "kk": "Kazakh", "fa": "Persian", "id": "Indonesian",
}
_TRANSLATOR_CODES = {"zh": "zh-CN"}


@dataclass
class SearchQuery:
    lang: str
    text: str
    source: str  # catalog | llm | translator | original


@dataclass
class QueryPlan:
    topic: str
    queries: list[SearchQuery] = field(default_factory=list)
    subtopics: list[str] = field(default_factory=list)
    english_topic: str | None = None
    direction_slug: str | None = None
    sources: list[str] = field(default_factory=list)

    def add(self, lang: str, text: str, source: str) -> None:
        text = " ".join((text or "").split())[:120]
        if not text:
            return
        key = (lang, text.lower())
        if any((q.lang, q.text.lower()) == key for q in self.queries):
            return
        self.queries.append(SearchQuery(lang, text, source))

    def to_dict(self) -> dict:
        return {
            "topic": self.topic,
            "english_topic": self.english_topic,
            "direction_slug": self.direction_slug,
            "subtopics": self.subtopics,
            "sources": self.sources,
            "queries": [{"lang": q.lang, "text": q.text, "source": q.source} for q in self.queries],
        }


# ------------------------------------------------------------------ Claude
class _LangQueries(BaseModel):
    lang: str = Field(description="ISO 639-1 language code from the requested list")
    queries: list[str] = Field(description="1-2 short natural search queries in that language")


class _LLMPlan(BaseModel):
    english_topic: str = Field(description="The topic restated in English, 2-6 words")
    subtopics_uz: list[str] = Field(description="Up to 6 narrower sub-areas of the topic, written in Uzbek (Latin script)")
    per_language: list[_LangQueries]


_SYSTEM_PROMPT = (
    "You write search queries for a video discovery engine that searches YouTube, Bilibili, Niconico, "
    "Dailymotion and PeerTube. The user gives a topic or field of interest, usually in Uzbek. "
    "Users want high-quality, informative videos: tutorials, how-to guides, demonstrations of methods and "
    "techniques, practical tips. For each requested language, write the queries a native speaker of that "
    "language would type to find such videos on that topic. Keep each query short (2-6 words), use the "
    "terminology that is common in that language's video community, and do not just transliterate. "
    "If the topic is broad (e.g. 'ustachilik' = handyman/craftsman work), pick queries that cover its "
    "most useful core and list its main sub-areas as subtopics."
)

_llm_disabled_until = 0.0


def _llm_available() -> bool:
    s = get_settings()
    return s.llm_enabled and time.time() >= _llm_disabled_until


def expand_with_llm(topic: str, languages: list[str], *, hint_keywords: dict[str, list[str]] | None = None) -> _LLMPlan | None:
    """Claude orqali ko'p tilli so'rovlar. Ishonch ma'lumotlari bo'lmasa yoki xato bo'lsa None."""
    global _llm_disabled_until
    if not _llm_available():
        return None
    s = get_settings()
    try:
        import anthropic
    except ImportError:  # pragma: no cover
        return None

    lang_list = ", ".join(f"{code} ({LANG_NAMES.get(code, code)})" for code in languages)
    user_msg = f"Topic: {topic}\nLanguages: {lang_list}"
    if hint_keywords:
        user_msg += "\nExisting catalog keywords for this topic (you may improve on them):\n" + json.dumps(
            hint_keywords, ensure_ascii=False)
    try:
        client = anthropic.Anthropic(timeout=s.llm_timeout, max_retries=1)
        response = client.beta.messages.create(
            model=s.llm_model,
            max_tokens=4000,
            system=_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_msg}],
            output_config={
                "effort": "low",
                "format": {"type": "json_schema", "schema": _llm_schema()},
            },
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.AuthenticationError:
        log.warning("Claude: autentifikatsiya xatosi — 10 daqiqaga o'chirildi, tarjimon ishlatiladi")
        _llm_disabled_until = time.time() + 600
        return None
    except anthropic.PermissionDeniedError:
        log.warning("Claude: ruxsat yo'q — 10 daqiqaga o'chirildi")
        _llm_disabled_until = time.time() + 600
        return None
    except anthropic.RateLimitError:
        log.warning("Claude: rate limit — tarjimon ishlatiladi")
        return None
    except anthropic.APIStatusError as e:
        log.warning("Claude API xatosi %s: %s", e.status_code, e.message)
        return None
    except anthropic.APIConnectionError as e:
        log.warning("Claude'ga ulanib bo'lmadi: %s", e)
        return None
    except Exception as e:  # ishonch ma'lumotlari umuman yo'q va h.k.
        if "authentication" in str(e).lower():
            log.info("Claude kaliti sozlanmagan (ANTHROPIC_API_KEY yoki `ant auth login`) — tarjimon ishlatiladi")
        else:
            log.warning("Claude ishlatilmadi (%s: %s) — tarjimon ishlatiladi", type(e).__name__, str(e)[:200])
        _llm_disabled_until = time.time() + 600
        return None

    if response.stop_reason == "refusal":
        log.warning("Claude so'rovni rad etdi: %s", getattr(response.stop_details, "category", None))
        return None
    text = next((b.text for b in response.content if getattr(b, "type", None) == "text"), None)
    if not text:
        return None
    try:
        plan = _LLMPlan.model_validate_json(text)
    except Exception as e:
        log.warning("Claude javobini o'qib bo'lmadi: %s", e)
        return None
    return plan


def _llm_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "english_topic": {"type": "string"},
            "subtopics_uz": {"type": "array", "items": {"type": "string"}},
            "per_language": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "lang": {"type": "string"},
                        "queries": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["lang", "queries"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["english_topic", "subtopics_uz", "per_language"],
        "additionalProperties": False,
    }


# ------------------------------------------------------------------ tarjimon (zaxira)
def translate(text: str, target: str, source: str = "auto") -> str | None:
    s = get_settings()
    if not s.translator_enabled:
        return None
    key = "tr:" + hashlib.sha1(f"{source}|{target}|{text}".encode()).hexdigest()
    cached = cache_get_json(key)
    if cached:
        return cached
    try:
        from deep_translator import GoogleTranslator

        out = GoogleTranslator(source=source, target=_TRANSLATOR_CODES.get(target, target)).translate(text)
    except Exception as e:
        log.debug("Tarjima xatosi (%s -> %s): %s", text, target, e)
        return None
    if out:
        cache_set_json(key, out, 30 * 24 * 3600)
    return out


def translate_many(text: str, languages: list[str], timeout: float = 15) -> dict[str, str]:
    out: dict[str, str] = {}
    if not languages:
        return out
    ex = ThreadPoolExecutor(max_workers=min(8, len(languages)), thread_name_prefix="translate")
    futs = {ex.submit(translate, text, lang): lang for lang in languages}
    try:
        for f in as_completed(futs, timeout=timeout):
            try:
                res = f.result()
            except Exception:
                res = None
            if res:
                out[futs[f]] = res
    except TimeoutError:
        log.warning("Tarjima vaqti tugadi (%d/%d tayyor)", len(out), len(languages))
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return out


# ------------------------------------------------------------------ asosiy funksiya
def build_query_plan(topic: str, languages: list[str] | None = None, *, direction=None, use_llm: bool = True) -> QueryPlan:
    """Mavzu uchun ko'p tilli qidiruv rejasini tuzadi.

    `direction` — katalogdagi yo'nalish (app.db.catalog.Direction); berilmasa, mavzu bo'yicha qidiriladi.
    """
    s = get_settings()
    languages = [l.lower() for l in (languages or s.search_languages)]
    topic = " ".join(topic.split())
    plan = QueryPlan(topic=topic)

    if direction is None:
        try:
            from app.db.catalog import find_direction

            direction = find_direction(topic)
        except Exception:
            log.exception("Katalogdan yo'nalish qidirishda xato")
            direction = None

    catalog_kw: dict[str, list[str]] = {}
    if direction is not None:
        plan.direction_slug = direction.slug
        catalog_kw = direction.keywords_by_lang()
        for lang in languages:
            for text in catalog_kw.get(lang, [])[:2]:
                plan.add(lang, text, "catalog")
        if catalog_kw.get("en"):
            plan.english_topic = catalog_kw["en"][0]
        try:
            from app.db.catalog import list_directions

            plan.subtopics = [c.name for c in list_directions(direction.slug)][:8]
        except Exception:
            pass
        plan.sources.append("catalog")

    cache_key = "plan:" + hashlib.sha1(f"{topic.lower()}|{','.join(sorted(languages))}".encode()).hexdigest()
    llm_plan = None
    cached = cache_get_json(cache_key)
    if cached:
        try:
            llm_plan = _LLMPlan.model_validate(cached)
        except Exception:
            llm_plan = None
    if llm_plan is None and use_llm:
        llm_plan = expand_with_llm(topic, languages, hint_keywords=catalog_kw or None)
        if llm_plan is not None:
            cache_set_json(cache_key, llm_plan.model_dump(), 7 * 24 * 3600)

    if llm_plan is not None:
        plan.sources.append("llm")
        plan.english_topic = plan.english_topic or llm_plan.english_topic
        for item in llm_plan.per_language:
            lang = item.lang.lower()[:5]
            if lang in languages:
                for q in item.queries[:2]:
                    plan.add(lang, q, "llm")
        if not plan.subtopics:
            plan.subtopics = [t for t in llm_plan.subtopics_uz if t][:8]
    else:
        missing = [l for l in languages if not any(q.lang == l for q in plan.queries)]
        if missing:
            translated = translate_many(topic, [l for l in missing if l != "uz"])
            if translated:
                plan.sources.append("translator")
            for lang, text in translated.items():
                plan.add(lang, text, "translator")
            if not plan.english_topic and translated.get("en"):
                plan.english_topic = translated["en"]

    # Asl matnni ham qidiramiz (foydalanuvchi tilida) — ayniqsa o'zbekcha kontent uchun
    plan.add("uz" if "uz" in languages else languages[0], topic, "original")
    if "original" not in plan.sources:
        plan.sources.append("original")
    # Ingliz tilidagi so'rov har doim bo'lsin — eng katta kontent bazasi
    if "en" in languages and not any(q.lang == "en" for q in plan.queries) and plan.english_topic:
        plan.add("en", plan.english_topic, "translator")
    return plan
