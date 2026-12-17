"""Metadata ombori bilan ishlash funksiyalari (sinxron; async koddan `asyncio.to_thread` orqali chaqiriladi)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from sqlalchemy import delete, func, select, update

from app.db.models import Event, Job, SearchRequest, SearchResult, SystemSnapshot, User, Video, utcnow
from app.db.session import meta_session
from app.logging_setup import log_job_event

log = logging.getLogger(__name__)

ACTIVE_JOB_STATUSES = ("queued", "downloading", "cutting", "compressing", "uploading")


# ------------------------------------------------------------------ users
def upsert_telegram_user(telegram_id: int, username: str | None, full_name: str | None, language_code: str | None) -> User:
    with meta_session() as s:
        user = s.scalar(select(User).where(User.telegram_id == telegram_id))
        if user is None:
            user = User(telegram_id=telegram_id, username=username, full_name=full_name, language_code=language_code)
            s.add(user)
        else:
            user.username, user.full_name, user.language_code = username, full_name, language_code
            user.last_seen_at = utcnow()
        s.flush()
        return user


def get_user_by_telegram(telegram_id: int) -> User | None:
    with meta_session() as s:
        return s.scalar(select(User).where(User.telegram_id == telegram_id))


def set_user_banned(telegram_id: int, banned: bool) -> bool:
    with meta_session() as s:
        res = s.execute(update(User).where(User.telegram_id == telegram_id).values(is_banned=banned))
        return res.rowcount > 0


# ------------------------------------------------------------------ events (audit)
def add_event(kind: str, message: str = "", *, level: str = "INFO", job_id: str | None = None,
              search_id: str | None = None, user_id: int | None = None, **data: Any) -> None:
    """Hodisani ham DB'ga (panel uchun), ham jobs.log fayliga yozadi."""
    lvl = getattr(logging, level.upper(), logging.INFO)
    log_job_event(kind, message, level=lvl, job_id=job_id, search_id=search_id, user_id=user_id, **data)
    try:
        with meta_session() as s:
            s.add(Event(kind=kind, message=message[:2000], level=level.upper(), job_id=job_id,
                        search_id=search_id, user_id=user_id, data=data or None))
    except Exception:
        log.exception("Hodisani DB'ga yozib bo'lmadi: %s", kind)


def list_events(limit: int = 100, level: str | None = None, kind: str | None = None) -> list[Event]:
    with meta_session() as s:
        q = select(Event).order_by(Event.id.desc()).limit(min(limit, 1000))
        if level:
            q = q.where(Event.level == level.upper())
        if kind:
            q = q.where(Event.kind == kind)
        return list(s.scalars(q))


# ------------------------------------------------------------------ search
def create_search(topic: str, *, user_id: int | None = None, source: str = "api", direction_slug: str | None = None,
                  languages: list[str] | None = None, platforms: list[str] | None = None,
                  chat_id: int | None = None, message_id: int | None = None) -> SearchRequest:
    with meta_session() as s:
        req = SearchRequest(topic=topic.strip()[:500], user_id=user_id, source=source, direction_slug=direction_slug,
                            languages=languages, platforms=platforms, chat_id=chat_id, message_id=message_id)
        s.add(req)
        s.flush()
        return req


def get_search(search_id: str) -> SearchRequest | None:
    with meta_session() as s:
        return s.get(SearchRequest, search_id)


def update_search(search_id: str, **fields: Any) -> None:
    with meta_session() as s:
        s.execute(update(SearchRequest).where(SearchRequest.id == search_id).values(**fields))


def upsert_video(c: dict[str, Any], *, direction_slug: str | None = None) -> int:
    """Nomzod videoni saqlaydi/yangilaydi va uning ID'sini qaytaradi."""
    with meta_session() as s:
        v = s.scalar(select(Video).where(Video.platform == c["platform"], Video.external_id == str(c["external_id"])))
        if v is None:
            v = Video(platform=c["platform"], external_id=str(c["external_id"]), url=c["url"])
            s.add(v)
        for f in ("url", "title", "channel", "duration", "view_count", "like_count", "upload_date",
                  "language", "thumbnail", "height"):
            val = c.get(f)
            if val not in (None, ""):
                setattr(v, f, val)
        if c.get("description"):
            v.description = str(c["description"])[:1500]
        if c.get("score") is not None:
            v.quality_score = float(c["score"])
        if direction_slug and not v.direction_slug:
            v.direction_slug = direction_slug
        v.last_seen_at = utcnow()
        s.flush()
        return v.id


def save_search_results(search_id: str, ranked: Iterable[dict[str, Any]], *, direction_slug: str | None = None) -> int:
    count = 0
    rows = []
    for rank, c in enumerate(ranked, start=1):
        vid = upsert_video(c, direction_slug=direction_slug)
        rows.append(SearchResult(request_id=search_id, video_id=vid, rank=rank, score=float(c.get("score") or 0),
                                 query_lang=c.get("query_lang"), query_text=c.get("query_text"),
                                 score_details=c.get("score_details")))
        count += 1
    with meta_session() as s:
        s.execute(delete(SearchResult).where(SearchResult.request_id == search_id))
        s.add_all(rows)
    return count


def get_search_results(search_id: str, offset: int = 0, limit: int = 10) -> list[tuple[SearchResult, Video]]:
    with meta_session() as s:
        q = (select(SearchResult, Video).join(Video, Video.id == SearchResult.video_id)
             .where(SearchResult.request_id == search_id).order_by(SearchResult.rank).offset(offset).limit(limit))
        return [(r, v) for r, v in s.execute(q).all()]


def count_search_results(search_id: str) -> int:
    with meta_session() as s:
        return s.scalar(select(func.count()).select_from(SearchResult).where(SearchResult.request_id == search_id)) or 0


def get_video(video_id: int) -> Video | None:
    with meta_session() as s:
        return s.get(Video, video_id)


def library_videos(direction_slug: str | None = None, limit: int = 30, offset: int = 0) -> list[Video]:
    """Avtomatik yig'ilgan videolar kutubxonasi (eng sifatlilari birinchi)."""
    with meta_session() as s:
        q = select(Video).order_by(Video.quality_score.desc()).offset(offset).limit(limit)
        if direction_slug:
            q = q.where(Video.direction_slug == direction_slug)
        return list(s.scalars(q))


def recent_searches(limit: int = 50) -> list[SearchRequest]:
    with meta_session() as s:
        return list(s.scalars(select(SearchRequest).order_by(SearchRequest.created_at.desc()).limit(limit)))


# ------------------------------------------------------------------ jobs
def create_job(source_url: str, *, kind: str = "clip", user_id: int | None = None, start_sec: float | None = None,
               end_sec: float | None = None, video_id: int | None = None, via: str = "api",
               chat_id: int | None = None, message_id: int | None = None, title: str | None = None) -> Job:
    with meta_session() as s:
        job = Job(source_url=source_url, kind=kind, user_id=user_id, start_sec=start_sec, end_sec=end_sec,
                  video_id=video_id, via=via, chat_id=chat_id, message_id=message_id, title=title)
        s.add(job)
        s.flush()
        return job


def get_job(job_id: str) -> Job | None:
    with meta_session() as s:
        return s.get(Job, job_id)


def get_job_by_token(token: str) -> Job | None:
    with meta_session() as s:
        return s.scalar(select(Job).where(Job.download_token == token))


def update_job(job_id: str, **fields: Any) -> None:
    with meta_session() as s:
        s.execute(update(Job).where(Job.id == job_id).values(**fields))


def increment_job_attempts(job_id: str) -> int:
    with meta_session() as s:
        job = s.get(Job, job_id)
        if job is None:
            return 0
        job.attempts = (job.attempts or 0) + 1
        return job.attempts


def list_jobs(*, user_id: int | None = None, status: str | None = None, limit: int = 20, offset: int = 0) -> list[Job]:
    with meta_session() as s:
        q = select(Job).order_by(Job.created_at.desc()).offset(offset).limit(min(limit, 500))
        if user_id is not None:
            q = q.where(Job.user_id == user_id)
        if status:
            q = q.where(Job.status == status)
        return list(s.scalars(q))


def count_active_jobs(user_id: int) -> int:
    with meta_session() as s:
        return s.scalar(select(func.count()).select_from(Job)
                        .where(Job.user_id == user_id, Job.status.in_(ACTIVE_JOB_STATUSES))) or 0


def expired_jobs(now: datetime | None = None) -> list[Job]:
    now = now or utcnow()
    with meta_session() as s:
        return list(s.scalars(select(Job).where(Job.status == "done", Job.expires_at.is_not(None), Job.expires_at < now)))


def stale_active_jobs(older_than_minutes: int = 90) -> list[Job]:
    """Worker qulab tushgani sababli "osilib" qolgan vazifalar."""
    cutoff = utcnow() - timedelta(minutes=older_than_minutes)
    with meta_session() as s:
        return list(s.scalars(select(Job).where(Job.status.in_(ACTIVE_JOB_STATUSES), Job.created_at < cutoff)))


# ------------------------------------------------------------------ monitoring
def add_snapshot(**fields: Any) -> None:
    with meta_session() as s:
        s.add(SystemSnapshot(**fields))
        s.execute(delete(SystemSnapshot).where(SystemSnapshot.ts < utcnow() - timedelta(days=7)))


def recent_snapshots(limit: int = 120) -> list[SystemSnapshot]:
    with meta_session() as s:
        rows = list(s.scalars(select(SystemSnapshot).order_by(SystemSnapshot.id.desc()).limit(limit)))
        return list(reversed(rows))


def stats(window_hours: int = 24) -> dict[str, Any]:
    since = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    with meta_session() as s:
        def count(model, *where):
            return s.scalar(select(func.count()).select_from(model).where(*where)) or 0

        job_status = dict(s.execute(select(Job.status, func.count()).group_by(Job.status)).all())
        job_status_window = dict(s.execute(select(Job.status, func.count()).where(Job.created_at >= since).group_by(Job.status)).all())
        search_status = dict(s.execute(select(SearchRequest.status, func.count()).group_by(SearchRequest.status)).all())
        errors_by_code = dict(s.execute(select(Job.error_code, func.count()).where(Job.status == "failed", Job.created_at >= since)
                                        .group_by(Job.error_code)).all())
        avg_job_ms = s.scalar(select(func.avg(Job.duration_ms)).where(Job.status == "done", Job.created_at >= since))
        avg_search_ms = s.scalar(select(func.avg(SearchRequest.duration_ms)).where(SearchRequest.status == "done",
                                                                                   SearchRequest.created_at >= since))
        platforms = dict(s.execute(select(Video.platform, func.count()).group_by(Video.platform)).all())
        bytes_out = s.scalar(select(func.coalesce(func.sum(Job.file_size), 0)).where(Job.status == "done", Job.created_at >= since))
        return {
            "users_total": count(User),
            "users_active_window": s.scalar(select(func.count(func.distinct(Job.user_id))).where(Job.created_at >= since)) or 0,
            "videos_indexed": count(Video),
            "videos_by_platform": platforms,
            "searches_total": count(SearchRequest),
            "searches_window": count(SearchRequest, SearchRequest.created_at >= since),
            "searches_by_status": search_status,
            "jobs_total": count(Job),
            "jobs_window": count(Job, Job.created_at >= since),
            "jobs_by_status": job_status,
            "jobs_by_status_window": job_status_window,
            "jobs_active": sum(v for k, v in job_status.items() if k in ACTIVE_JOB_STATUSES),
            "errors_by_code_window": {k or "UNKNOWN": v for k, v in errors_by_code.items()},
            "avg_job_seconds_window": round(avg_job_ms / 1000, 1) if avg_job_ms else None,
            "avg_search_seconds_window": round(avg_search_ms / 1000, 1) if avg_search_ms else None,
            "bytes_delivered_window": int(bytes_out or 0),
            "window_hours": window_hours,
        }
