"""So'rovlarni qabul qilish: tekshirish, limitlar, DB'ga yozish va navbatga qo'yish.

Telegram bot ham, REST API ham shu funksiyalardan foydalanadi.
"""

from __future__ import annotations

import logging

from app.config import get_settings
from app.core.cache import hit_rate_limit
from app.core.errors import AppError, InvalidUrlError, RateLimitedError
from app.core.validators import TimeRange, check_clip_length, parse_time_ranges, validate_url
from app.db import repo
from app.db.models import Job, SearchRequest

log = logging.getLogger(__name__)


class TopicError(AppError):
    code = "INVALID_TOPIC"
    default_message = "Mavzu 2 dan 200 belgigacha bo'lishi kerak."


def _check_rate(user_key: str) -> None:
    s = get_settings()
    if user_key == "admin":
        return
    if hit_rate_limit(user_key, s.rate_limit_per_minute):
        raise RateLimitedError()


def submit_search(
    topic: str,
    *,
    user_id: int | None = None,
    user_key: str | None = None,
    source: str = "api",
    direction_slug: str | None = None,
    languages: list[str] | None = None,
    platforms: list[str] | None = None,
    chat_id: int | None = None,
    message_id: int | None = None,
    enqueue: bool = True,
) -> SearchRequest:
    s = get_settings()
    topic = " ".join((topic or "").split())
    if not (2 <= len(topic) <= 200):
        raise TopicError()
    if user_key:
        _check_rate(user_key)
    from app.core.providers import PROVIDERS

    langs = [l.lower() for l in (languages or s.search_languages)][:15]
    plats = [p for p in (platforms or s.search_platforms) if p in PROVIDERS]
    req = repo.create_search(topic, user_id=user_id, source=source, direction_slug=direction_slug,
                             languages=langs, platforms=plats, chat_id=chat_id, message_id=message_id)
    repo.add_event("search_submitted", f"Qidiruv: {topic}", search_id=req.id, user_id=user_id, source=source)
    if enqueue:
        enqueue_search(req.id)
    return req


def enqueue_search(search_id: str) -> None:
    from app.worker.tasks import search_task

    search_task.apply_async(args=[search_id], queue="search")


def validate_job_request(url: str, ranges: list[TimeRange] | None, *, user_id: int | None = None,
                         user_key: str | None = None) -> str:
    """Havola va oraliqlarni tekshiradi; normallashtirilgan havolani qaytaradi."""
    s = get_settings()
    if not url:
        raise InvalidUrlError()
    clean = validate_url(url)
    for r in ranges or []:
        check_clip_length(r, s.max_clip_seconds)
    if user_key:
        _check_rate(user_key)
    if user_id is not None:
        active = repo.count_active_jobs(user_id)
        new = max(1, len(ranges or []))
        if active + new > s.max_active_jobs_per_user:
            raise RateLimitedError(
                f"Sizda {active} ta vazifa bajarilmoqda. Bir vaqtda ko'pi bilan {s.max_active_jobs_per_user} ta "
                f"vazifa bo'lishi mumkin — avvalgilari tugashini kuting."
            )
    return clean


def create_jobs(
    url: str,
    ranges: list[TimeRange] | None,
    *,
    user_id: int | None = None,
    user_key: str | None = None,
    via: str = "api",
    chat_id: int | None = None,
    video_id: int | None = None,
    title: str | None = None,
    enqueue: bool = True,
) -> list[Job]:
    """`ranges` bo'sh bo'lsa — to'liq yuklash vazifasi, aks holda har oraliq uchun alohida kesish vazifasi."""
    clean = validate_job_request(url, ranges, user_id=user_id, user_key=user_key)
    jobs: list[Job] = []
    if ranges:
        for r in ranges:
            jobs.append(repo.create_job(clean, kind="clip", user_id=user_id, start_sec=r.start, end_sec=r.end,
                                        video_id=video_id, via=via, chat_id=chat_id, title=title))
    else:
        jobs.append(repo.create_job(clean, kind="full", user_id=user_id, video_id=video_id, via=via,
                                    chat_id=chat_id, title=title))
    for j in jobs:
        repo.add_event("job_submitted", f"{j.kind}: {clean}", job_id=j.id, user_id=user_id, via=via,
                       start=j.start_sec, end=j.end_sec)
        if enqueue:
            enqueue_job(j.id)
    return jobs


def enqueue_job(job_id: str) -> None:
    from app.worker.tasks import media_task

    media_task.apply_async(args=[job_id], queue="media")


def parse_ranges_text(text: str) -> list[TimeRange]:
    s = get_settings()
    return parse_time_ranges(text, max_ranges=s.max_ranges_per_request, max_clip_seconds=s.max_clip_seconds)
