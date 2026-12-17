"""Yuklab olish va kesish pipeline'i.

  1. Havola qayta tekshiriladi (SSRF himoyasi worker'da ham)
  2. Video haqida ma'lumot olinadi (davomiylik, live emasligi, sarlavha)
  3. Vaqt oralig'i video davomiyligiga nisbatan tekshiriladi
  4. Faqat kerakli qism yuklanadi va FFmpeg bilan kesiladi (iloji bo'lmasa — to'liq yuklab, keyin kesish)
  5. Natija alohida faylga saqlanadi; Telegram limitidan katta bo'lsa — siqilgan nusxa tayyorlanadi
"""

from __future__ import annotations

import logging
import re
import shutil
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.config import get_settings
from app.core import ffmpeg, ytdlp_client
from app.core.errors import (
    AgeRestrictedError,
    AppError,
    FileTooLargeError,
    GeoBlockedError,
    LiveStreamError,
    PrivateVideoError,
    SourceTooLongError,
    StorageFullError,
    UnsupportedSiteError,
    VideoUnavailableError,
)
from app.core.validators import TimeRange, check_clip_length, format_ts, validate_url

log = logging.getLogger(__name__)

# Bu xatolarda boshqa usul bilan qayta urinishning foydasi yo'q
_FATAL_SOURCE_ERRORS = (PrivateVideoError, VideoUnavailableError, AgeRestrictedError, UnsupportedSiteError,
                        LiveStreamError, GeoBlockedError)

Reporter = Callable[[str, float | None], None]


@dataclass
class MediaResult:
    path: Path
    file_name: str
    size: int
    duration: float | None
    title: str
    platform: str | None
    source_duration: float | None
    width: int | None
    height: int | None
    telegram_path: Path | None  # Telegram'ga yuborish uchun (limitga sig'adigan) nusxa


def safe_filename(title: str, suffix: str = "", max_len: int = 80) -> str:
    t = unicodedata.normalize("NFKC", title or "video")
    t = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" .")[:max_len].strip() or "video"
    return f"{t}{suffix}"


def check_disk_space() -> None:
    s = get_settings()
    free_mb = shutil.disk_usage(s.data_dir).free / 1024 / 1024
    if free_mb < s.min_free_disk_mb:
        raise StorageFullError(detail=f"free={free_mb:.0f}MB < {s.min_free_disk_mb}MB")


def process_media(
    job_id: str,
    url: str,
    *,
    kind: str = "clip",
    start: float | None = None,
    end: float | None = None,
    report: Reporter | None = None,
    prepare_telegram_copy: bool = False,
) -> MediaResult:
    s = get_settings()
    report = report or (lambda stage, pct: None)
    check_disk_space()
    url = validate_url(url)

    report("info", None)
    info = ytdlp_client.extract_info(url)
    if ytdlp_client.is_live(info):
        raise LiveStreamError()
    title = info.get("title") or "video"
    platform = (info.get("extractor_key") or info.get("extractor") or "").lower() or None
    source_duration = info.get("duration")
    work_dir = s.download_dir / job_id
    out_dir = s.output_dir / job_id
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        if kind == "clip":
            rng = TimeRange(float(start or 0), end).resolve(source_duration)
            check_clip_length(rng, s.max_clip_seconds)
            assert rng.end is not None
            final_name = safe_filename(title, f" [{format_ts(rng.start)}-{format_ts(rng.end)}].mp4".replace(":", "."))
            final_path = out_dir / final_name
            produced = _make_clip(url, work_dir, rng, source_duration, report)
            report("cutting", 100)
        else:
            if source_duration and source_duration > s.max_full_download_seconds:
                raise SourceTooLongError(
                    f"Video {format_ts(source_duration)} davom etadi — to'liq yuklash chegarasi "
                    f"{format_ts(s.max_full_download_seconds)}. Kerakli qismini kesib oling."
                )
            final_name = safe_filename(title, ".mp4")
            final_path = out_dir / final_name
            report("downloading", 0)
            src, _ = ytdlp_client.download(url, work_dir, basename="source", max_height=s.video_max_height,
                                           on_progress=lambda p: report("downloading", p))
            if src.suffix.lower() != ".mp4":
                report("cutting", None)
                produced = work_dir / "remuxed.mp4"
                ffmpeg.remux_to_mp4(src, produced)
            else:
                produced = src

        shutil.move(str(produced), final_path)
        mi = ffmpeg.probe(final_path)

        tg_path = None
        if prepare_telegram_copy and mi.size > s.telegram_upload_limit_bytes:
            report("compressing", 0)
            candidate = out_dir / f"tg_{job_id[:8]}.mp4"
            try:
                ffmpeg.compress_to_size(final_path, candidate, int(s.telegram_upload_limit_bytes * 0.97),
                                        on_progress=lambda p: report("compressing", p))
                tg_path = candidate
            except FileTooLargeError as e:
                log.info("Telegram nusxasini siqib bo'lmadi (%s) — faqat havola yuboriladi", e.detail)
                candidate.unlink(missing_ok=True)
        elif prepare_telegram_copy:
            tg_path = final_path

        return MediaResult(path=final_path, file_name=final_path.name, size=mi.size, duration=mi.duration, title=title,
                           platform=platform, source_duration=source_duration, width=mi.width, height=mi.height,
                           telegram_path=tg_path)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _make_clip(url: str, work_dir: Path, rng: TimeRange, source_duration: float | None, report: Reporter) -> Path:
    """Avval faqat kerakli bo'limni yuklashga urinadi; bo'lmasa — to'liq yuklab, FFmpeg bilan kesadi."""
    s = get_settings()
    assert rng.end is not None
    precise = s.cut_mode == "precise"
    report("downloading", 0)
    try:
        path, _ = ytdlp_client.download(
            url, work_dir, basename="section", section=(rng.start, rng.end), precise=precise,
            max_height=s.video_max_height, on_progress=lambda p: report("downloading", p),
        )
        mi = ffmpeg.probe(path)
        expected = rng.end - rng.start
        # Bo'lim to'g'ri yuklanganini tekshiramiz (ba'zi saytlarda range ishlamasligi mumkin)
        if mi.duration and abs(mi.duration - expected) <= max(3.0, expected * 0.1):
            if path.suffix.lower() == ".mp4":
                return path
            out = work_dir / "clip.mp4"
            report("cutting", 0)
            ffmpeg.cut(path, out, 0, mi.duration, mode="precise", max_height=s.video_max_height,
                       on_progress=lambda p: report("cutting", p))
            return out
        log.warning("Bo'lim davomiyligi kutilganidan farq qiladi (%.1fs vs %.1fs) — to'liq yuklashga o'tamiz",
                    mi.duration or -1, expected)
    except _FATAL_SOURCE_ERRORS:
        raise
    except AppError as e:
        log.warning("Bo'limni yuklab bo'lmadi [%s] — to'liq yuklashga o'tamiz: %s", e.code, (e.detail or "")[:200])

    if source_duration and source_duration > s.max_source_duration:
        raise SourceTooLongError(detail=f"section download failed and source is {source_duration}s")
    for leftover in work_dir.glob("section.*"):
        leftover.unlink(missing_ok=True)
    report("downloading", 0)
    src, _ = ytdlp_client.download(url, work_dir, basename="source", max_height=s.video_max_height,
                                   on_progress=lambda p: report("downloading", p))
    out = work_dir / "clip.mp4"
    report("cutting", 0)
    ffmpeg.cut(src, out, rng.start, rng.end - rng.start, mode=s.cut_mode, max_height=s.video_max_height,
               on_progress=lambda p: report("cutting", p))
    return out
