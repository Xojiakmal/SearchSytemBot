"""Celery vazifalari."""

from __future__ import annotations

import logging
import shutil
import time
from datetime import timedelta
from pathlib import Path

from celery.exceptions import SoftTimeLimitExceeded

from app.config import get_settings
from app.core import presenter
from app.core.errors import AppError
from app.core.media_service import MediaResult, process_media
from app.core.notifier import TelegramError, get_notifier
from app.core.search_service import run_search
from app.db import repo
from app.db.models import Job, utcnow
from app.worker.celery_app import celery_app

log = logging.getLogger(__name__)


def _download_url(job: Job) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/files/{job.download_token}"


# ====================================================================== qidiruv
@celery_app.task(name="app.worker.tasks.search_task", bind=True, max_retries=1)
def search_task(self, search_id: str) -> None:
    from app.db.catalog import get_direction

    req = repo.get_search(search_id)
    if req is None or req.status == "done":
        return
    started = time.monotonic()
    repo.update_search(search_id, status="running", started_at=utcnow())
    notifier = get_notifier()
    direction = get_direction(req.direction_slug) if req.direction_slug else None
    try:
        outcome = run_search(req.topic, languages=req.languages, platforms=req.platforms, direction=direction)
    except Exception as e:  # AppError, SoftTimeLimitExceeded yoki kutilmagan xato
        err = e if isinstance(e, AppError) else AppError(detail=f"{type(e).__name__}: {e}")
        if not isinstance(e, AppError):
            log.exception("Qidiruvda kutilmagan xato: %s", search_id)
        repo.update_search(search_id, status="failed", error_code=err.code, error_message=err.user_message,
                           finished_at=utcnow(), duration_ms=int((time.monotonic() - started) * 1000))
        repo.add_event("search_failed", f"{req.topic}: {err.code} {err.detail or ''}"[:500], level="ERROR",
                       search_id=search_id, user_id=req.user_id)
        if req.chat_id and notifier.enabled:
            text = presenter.search_failed_text(req.topic, err.user_message)
            if not (req.message_id and notifier.edit_message(req.chat_id, req.message_id, text)):
                notifier.send_message(req.chat_id, text)
        return

    count = repo.save_search_results(search_id, outcome.results, direction_slug=outcome.plan.direction_slug)
    plan = outcome.plan.to_dict()
    plan["provider_stats"] = outcome.provider_stats
    plan["errors"] = outcome.errors[:20]
    plan["candidates_total"] = outcome.candidates_total
    duration_ms = int((time.monotonic() - started) * 1000)
    repo.update_search(search_id, status="done", plan=plan, result_count=count, finished_at=utcnow(),
                       duration_ms=duration_ms, direction_slug=outcome.plan.direction_slug or req.direction_slug)
    repo.add_event("search_done", f"«{req.topic}»: {count} natija ({outcome.candidates_total} nomzod), "
                                  f"{duration_ms / 1000:.1f}s", search_id=search_id, user_id=req.user_id,
                   results=count, candidates=outcome.candidates_total, sources=outcome.plan.sources)

    if req.chat_id and notifier.enabled:
        fresh = repo.get_search(search_id)
        rows = repo.get_search_results(search_id, 0, presenter.PER_PAGE)
        text, kb = presenter.search_results_page(fresh, rows, count, 0)
        if not (req.message_id and notifier.edit_message(req.chat_id, req.message_id, text, kb)):
            notifier.send_message(req.chat_id, text, kb)


# ====================================================================== yuklash / kesish
class _Reporter:
    """Jarayon holatini DB'ga va Telegram xabariga (cheklangan tezlikda) yozadi."""

    def __init__(self, job: Job):
        self.job = job
        self.notifier = get_notifier()
        self._last_db = 0.0
        self._last_tg = 0.0
        self._last_text = ""

    def __call__(self, stage: str, pct: float | None) -> None:
        now = time.monotonic()
        status = stage if stage in ("downloading", "cutting", "compressing", "uploading") else "downloading"
        if now - self._last_db >= 2 or pct in (None, 0, 100):
            self._last_db = now
            try:
                repo.update_job(self.job.id, status=status, progress=round(pct or 0, 1))
            except Exception:
                log.debug("progress DB yozuvi xatosi", exc_info=True)
        if self.job.chat_id and self.job.message_id and self.notifier.enabled and now - self._last_tg >= 4:
            text = presenter.job_status_text(self.job, stage, pct)
            if text != self._last_text:
                self._last_tg = now
                self._last_text = text
                self.notifier.edit_message(self.job.chat_id, self.job.message_id, text)


@celery_app.task(name="app.worker.tasks.media_task", bind=True, max_retries=2)
def media_task(self, job_id: str) -> None:
    s = get_settings()
    job = repo.get_job(job_id)
    if job is None or job.status in ("done", "expired"):
        return
    started = time.monotonic()
    attempts = repo.increment_job_attempts(job_id)
    repo.update_job(job_id, status="downloading", started_at=job.started_at or utcnow(), error_code=None, error_message=None)
    repo.add_event("download_started", f"{job.kind} {job.source_url}", job_id=job_id, user_id=job.user_id,
                   attempt=attempts, start=job.start_sec, end=job.end_sec)
    reporter = _Reporter(job)
    try:
        result = process_media(job_id, job.source_url, kind=job.kind, start=job.start_sec, end=job.end_sec,
                               report=reporter, prepare_telegram_copy=bool(job.chat_id))
    except AppError as e:
        if e.retryable and self.request.retries < self.max_retries:
            countdown = 30 * (self.request.retries + 1)
            repo.update_job(job_id, status="queued", error_code=e.code, error_message=e.user_message)
            repo.add_event("job_retry", f"{e.code}: {e.detail or ''}"[:500], level="WARNING", job_id=job_id,
                           user_id=job.user_id, countdown=countdown)
            if job.chat_id and job.message_id:
                get_notifier().edit_message(job.chat_id, job.message_id,
                                            presenter.job_status_text(job, "queued") +
                                            f"\n⚠️ {presenter.esc(e.user_message)}\n🔁 {countdown} soniyadan keyin qayta urinamiz.")
            raise self.retry(countdown=countdown)
        _fail_job(job, e, started)
        return
    except SoftTimeLimitExceeded:
        _fail_job(job, AppError("Vazifa juda uzoq davom etdi va to'xtatildi.", detail="soft time limit"), started)
        return
    except Exception as e:  # kutilmagan xato — foydalanuvchiga umumiy xabar, logga to'liq traceback
        log.exception("media_task kutilmagan xato: %s", job_id)
        _fail_job(job, AppError(detail=f"{type(e).__name__}: {e}"), started)
        return

    duration_ms = int((time.monotonic() - started) * 1000)
    repo.update_job(
        job_id, status="uploading" if job.chat_id else "done", progress=100, output_path=str(result.path),
        file_name=result.file_name, file_size=result.size, clip_duration=result.duration, title=result.title,
        platform=result.platform, source_duration=result.source_duration,
        expires_at=utcnow() + timedelta(hours=s.file_ttl_hours), finished_at=utcnow(), duration_ms=duration_ms,
    )
    repo.add_event("cut_done" if job.kind == "clip" else "download_done",
                   f"{result.title[:100]} — {presenter.human_size(result.size)}, {duration_ms / 1000:.1f}s",
                   job_id=job_id, user_id=job.user_id, size=result.size, seconds=round(duration_ms / 1000, 1),
                   platform=result.platform)
    if job.chat_id:
        _deliver(repo.get_job(job_id), result)
        repo.update_job(job_id, status="done")


def _fail_job(job: Job, err: AppError, started: float) -> None:
    repo.update_job(job.id, status="failed", error_code=err.code, error_message=err.user_message,
                    finished_at=utcnow(), duration_ms=int((time.monotonic() - started) * 1000))
    repo.add_event("job_failed", f"{err.code}: {err.detail or err.user_message}"[:1000], level="ERROR",
                   job_id=job.id, user_id=job.user_id, url=job.source_url)
    notifier = get_notifier()
    if job.chat_id and notifier.enabled:
        text = presenter.job_failed_text(job, err.user_message)
        if not (job.message_id and notifier.edit_message(job.chat_id, job.message_id, text)):
            notifier.send_message(job.chat_id, text)


def _deliver(job: Job, result: MediaResult) -> None:
    """Tayyor faylni Telegram orqali yuboradi; limitdan katta bo'lsa — faqat havola."""
    s = get_settings()
    notifier = get_notifier()
    if not notifier.enabled or not job.chat_id:
        return
    url = _download_url(job)
    tg = result.telegram_path
    try:
        if tg and tg.exists() and tg.stat().st_size <= s.telegram_upload_limit_bytes:
            if job.message_id:
                notifier.edit_message(job.chat_id, job.message_id, presenter.job_status_text(job, "uploading"))
            file_id = notifier.send_video(job.chat_id, tg, presenter.job_done_caption(job, url),
                                          reply_markup=presenter.download_kb(url), duration=result.duration,
                                          width=result.width, height=result.height)
            if file_id:
                repo.update_job(job.id, telegram_file_id=file_id)
            if job.message_id:
                notifier.delete_message(job.chat_id, job.message_id)
        else:
            text = presenter.job_link_only_text(job, url, s.file_ttl_hours, s.telegram_upload_limit_mb)
            if not (job.message_id and notifier.edit_message(job.chat_id, job.message_id, text, presenter.download_kb(url))):
                notifier.send_message(job.chat_id, text, presenter.download_kb(url))
        repo.add_event("delivered", f"Telegram: {job.chat_id}", job_id=job.id, user_id=job.user_id)
    except TelegramError as e:
        log.warning("Telegram'ga yuborib bo'lmadi (%s) — havola yuboriladi", e.description)
        repo.add_event("delivery_failed", e.description[:500], level="WARNING", job_id=job.id, user_id=job.user_id)
        text = presenter.job_link_only_text(job, url, s.file_ttl_hours, s.telegram_upload_limit_mb)
        # Avval tugma bilan, rad etilsa — tugmasiz (oddiy matn har doim o'tishi kerak)
        for markup in (presenter.download_kb(url), None):
            try:
                notifier.send_message(job.chat_id, text, markup)
                if job.message_id:
                    notifier.delete_message(job.chat_id, job.message_id)
                repo.add_event("delivered", f"Telegram (havola): {job.chat_id}", job_id=job.id, user_id=job.user_id)
                break
            except TelegramError as e2:
                if markup is None:
                    log.error("Havolani ham yuborib bo'lmadi: %s", e2.description)
                    repo.add_event("delivery_failed", f"havola: {e2.description[:450]}", level="ERROR",
                                   job_id=job.id, user_id=job.user_id)
    finally:
        if tg and tg != result.path:
            tg.unlink(missing_ok=True)


# ====================================================================== avtomatlashtirish
@celery_app.task(name="app.worker.tasks.crawl_directions_task")
def crawl_directions_task(max_per_run: int = 3) -> int:
    """Katalogdagi `auto_crawl` yo'nalishlarni davriy ravishda qidirib, videolar kutubxonasini yangilaydi."""
    from app.core.requests_service import submit_search
    from app.db.catalog import directions_due_for_crawl, mark_crawled

    due = directions_due_for_crawl()[:max_per_run]
    for d in due:
        kw = d.keywords_by_lang()
        topic = (kw.get("uz") or [d.name])[0]
        submit_search(topic, source="crawler", direction_slug=d.slug)
        mark_crawled(d.slug)
        log.info("Avtomatik yig'ish navbatga qo'yildi: %s", d.slug)
    return len(due)


@celery_app.task(name="app.worker.tasks.cleanup_task")
def cleanup_task() -> dict:
    """Muddati o'tgan fayllarni o'chiradi va osilib qolgan vazifalarni yopadi."""
    s = get_settings()
    removed = 0
    for job in repo.expired_jobs():
        if job.output_path:
            shutil.rmtree(Path(job.output_path).parent, ignore_errors=True)
        repo.update_job(job.id, status="expired", output_path=None)
        removed += 1
    stale = 0
    for job in repo.stale_active_jobs(older_than_minutes=90):
        repo.update_job(job.id, status="failed", error_code="TIMEOUT", error_message="Vazifa vaqtida tugamadi.",
                        finished_at=utcnow())
        stale += 1
    # Eski vaqtinchalik yuklamalar (worker qulagan bo'lsa qolib ketadi)
    orphan = 0
    cutoff = time.time() - 3 * 3600
    for d in s.download_dir.glob("*"):
        try:
            if d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True) if d.is_dir() else d.unlink(missing_ok=True)
                orphan += 1
        except OSError:
            pass
    if removed or stale or orphan:
        repo.add_event("cleanup", f"o'chirildi={removed}, osilgan={stale}, vaqtinchalik={orphan}")
    return {"expired": removed, "stale": stale, "orphan": orphan}


@celery_app.task(name="app.worker.tasks.snapshot_task")
def snapshot_task() -> None:
    from app.core.monitoring import queue_lengths, system_stats

    st = system_stats()
    q = queue_lengths()
    try:
        active = repo.stats(window_hours=1).get("jobs_active", 0)
    except Exception:
        active = 0
    repo.add_snapshot(cpu_percent=st["cpu_percent"], mem_percent=st["mem_percent"], mem_used_mb=st["mem_used_mb"],
                      disk_percent=st["disk_percent"], disk_free_mb=st["disk_free_mb"], data_dir_mb=st["data_dir_mb"],
                      queue_search=q.get("search") or 0, queue_media=q.get("media") or 0, active_jobs=active)
