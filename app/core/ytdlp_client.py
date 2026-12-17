"""yt-dlp o'rami: ma'lumot olish, qidirish va (qisman) yuklab olish.

Har bir so'rov proksi + User-Agent rotatsiyasi bilan bajariladi; bloklanish yoki tarmoq
xatosida keyingi proksi bilan qayta urinadi.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Callable

import yt_dlp
from yt_dlp.utils import DownloadError, ExtractorError, download_range_func

from app.config import get_settings
from app.core.errors import AppError, DownloadFailedError, SourceBlockedError, classify_ytdlp_error
from app.core.proxy import get_proxy_pool, mask_proxy, random_user_agent

log = logging.getLogger(__name__)


class _QuietLogger:
    """yt-dlp xabarlarini bizning logger'ga yo'naltiradi."""

    def debug(self, msg):
        if not msg.startswith("[debug] "):
            log.debug("yt-dlp: %s", msg)

    def info(self, msg):
        log.debug("yt-dlp: %s", msg)

    def warning(self, msg):
        log.debug("yt-dlp warning: %s", msg)

    def error(self, msg):
        log.debug("yt-dlp error: %s", msg)


def base_options(proxy: str | None = None, *, user_agent: str | None = None) -> dict[str, Any]:
    s = get_settings()
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _QuietLogger(),
        "socket_timeout": 20,
        "retries": 3,
        "fragment_retries": 5,
        "extractor_retries": 2,
        "noplaylist": True,
        "geo_bypass": True,
        "check_formats": False,
        "cachedir": str(s.data_dir / "ytdlp-cache"),
    }
    if s.ytdlp_js_runtime:
        opts["js_runtimes"] = {s.ytdlp_js_runtime: {}}
    if proxy:
        opts["proxy"] = proxy
    if user_agent:
        opts["http_headers"] = {"User-Agent": user_agent, "Accept-Language": "en-US,en;q=0.9"}
    if s.ytdlp_cookies_file and Path(s.ytdlp_cookies_file).exists():
        opts["cookiefile"] = str(s.ytdlp_cookies_file)
    return opts


def run_with_rotation(fn: Callable[[dict[str, Any]], Any], *, attempts: int | None = None, what: str = "yt-dlp") -> Any:
    """`fn(opts)` ni proksi/UA almashtirib, qayta urinishlar bilan bajaradi."""
    s = get_settings()
    pool = get_proxy_pool()
    attempts = attempts or max(1, s.download_retries)
    tried: set[str] = set()
    last_err: AppError | None = None
    for attempt in range(1, attempts + 1):
        proxy = pool.get(exclude=tried)
        if proxy:
            tried.add(proxy)
        ua = random_user_agent() if s.rotate_user_agent else None
        opts = base_options(proxy, user_agent=ua)
        try:
            result = fn(opts)
            pool.report_success(proxy)
            return result
        except AppError as e:
            last_err = e
        except (DownloadError, ExtractorError) as e:
            last_err = classify_ytdlp_error(str(e))
        except OSError as e:
            last_err = classify_ytdlp_error(str(e))
        assert last_err is not None
        log.warning(
            "%s urinish %d/%d muvaffaqiyatsiz [%s] proksi=%s: %s",
            what, attempt, attempts, last_err.code, mask_proxy(proxy) if proxy else "-", (last_err.detail or "")[:200],
        )
        if not last_err.retryable or attempt == attempts:
            break
        pool.report_failure(proxy, hard=isinstance(last_err, SourceBlockedError))
        time.sleep(min(8, 1.5 * 2 ** (attempt - 1)))
    raise last_err or DownloadFailedError()


def extract_info(url: str) -> dict[str, Any]:
    """Videoni yuklamasdan ma'lumotlarini oladi (sarlavha, davomiylik, formatlar...)."""

    def _do(opts):
        opts = {**opts, "skip_download": True}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        if info is None:
            raise DownloadFailedError(detail="no info")
        if info.get("_type") in ("playlist", "multi_video"):
            entries = [e for e in (info.get("entries") or []) if e]
            if not entries:
                raise DownloadFailedError("Havolada video topilmadi.")
            info = entries[0]
        return ydl.sanitize_info(info)

    return run_with_rotation(_do, what=f"info {url}")


def flat_search(query_url: str, *, timeout: int = 20) -> list[dict[str, Any]]:
    """`ytsearch10:...` kabi qidiruv; faqat ro'yxat sahifasi o'qiladi (tez)."""

    def _do(opts):
        opts = {**opts, "skip_download": True, "extract_flat": "in_playlist", "socket_timeout": timeout, "noplaylist": False}
        with yt_dlp.YoutubeDL(opts) as ydl:
            res = ydl.extract_info(query_url, download=False)
        return [e for e in (res or {}).get("entries") or [] if e]

    return run_with_rotation(_do, attempts=2, what=f"search {query_url[:60]}")


def format_selector(max_height: int) -> str:
    """H.264 (avc1) + AAC afzal — Telegram va barcha pleyerlarda muammosiz ochiladi."""
    h = max_height
    return (
        f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={h}][ext=mp4]+ba[ext=m4a]/bv*[height<={h}]+ba/"
        f"b[height<={h}][ext=mp4]/b[height<={h}]/bv*+ba/b"
    )


# Aniq kesishda (force_keyframes_at_cuts) yt-dlp ichidagi ffmpeg chiqish parametrlari
PRECISE_FFMPEG_OUT = [
    "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
    "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
]


def download(
    url: str,
    out_dir: Path,
    *,
    basename: str,
    section: tuple[float, float] | None = None,
    precise: bool = True,
    max_height: int = 1080,
    on_progress: Callable[[float], None] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Videoni (yoki faqat `section` qismini) yuklab oladi. (fayl_yo'li, info) qaytaradi.

    `section` berilganda faqat shu oraliq yuklanadi (butun video emas — tez va tejamkor).
    `precise=True` bo'lsa, oraliq kadrgacha aniq kesiladi (H.264/AAC ga qayta kodlanadi);
    aks holda kalit kadrlar bo'yicha qayta kodlamasdan (juda tez) kesiladi.
    """
    out_dir.mkdir(parents=True, exist_ok=True)

    def hook(d):
        if not on_progress or d.get("status") != "downloading":
            return
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        done = d.get("downloaded_bytes")
        if total and done:
            try:
                on_progress(min(100.0, done / total * 100))
            except Exception:
                pass

    def _do(opts):
        # Avvalgi muvaffaqiyatsiz urinishdan qolgan qismlarni tozalaymiz
        for leftover in out_dir.glob(f"{basename}.*"):
            leftover.unlink(missing_ok=True)
        opts = {
            **opts,
            "format": format_selector(max_height),
            "merge_output_format": "mp4",
            "outtmpl": str(out_dir / f"{basename}.%(ext)s"),
            "progress_hooks": [hook],
            "overwrites": True,
            "continuedl": False,
            "concurrent_fragment_downloads": 4,
        }
        if section:
            opts["download_ranges"] = download_range_func(None, [section])
            opts["force_keyframes_at_cuts"] = precise
            if precise:
                opts["external_downloader_args"] = {"ffmpeg_o": PRECISE_FFMPEG_OUT}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if info and info.get("_type") in ("playlist", "multi_video"):
                info = next((e for e in info.get("entries") or [] if e), None)
            if not info:
                raise DownloadFailedError(detail="no info after download")
            path = None
            for rd in info.get("requested_downloads") or []:
                fp = rd.get("filepath") or rd.get("_filename")
                if fp and Path(fp).exists():
                    path = Path(fp)
            if path is None:
                candidates = sorted(
                    (p for p in out_dir.glob(f"{basename}.*") if p.suffix not in (".part", ".ytdl") and p.is_file()),
                    key=lambda p: p.stat().st_size, reverse=True,
                )
                path = candidates[0] if candidates else None
            if path is None or path.stat().st_size == 0:
                raise DownloadFailedError(detail="downloaded file not found")
            return path, ydl.sanitize_info(info)

    return run_with_rotation(_do, what=f"download {url}")


def is_live(info: dict[str, Any]) -> bool:
    return bool(info.get("is_live")) or info.get("live_status") in ("is_live", "is_upcoming", "post_live")
