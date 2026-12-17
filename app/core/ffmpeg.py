"""FFmpeg/FFprobe o'ramlari: kesish, formatlash, siqish."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.core.errors import CutFailedError, FileTooLargeError

log = logging.getLogger(__name__)

ProgressCb = Callable[[float], None]


@dataclass
class MediaInfo:
    duration: float | None
    width: int | None
    height: int | None
    has_video: bool
    has_audio: bool
    size: int
    format_name: str | None = None


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def ffmpeg_version() -> str | None:
    if not shutil.which("ffmpeg"):
        return None
    try:
        out = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, timeout=10).stdout
        return out.splitlines()[0] if out else None
    except Exception:
        return None


def probe(path: str | Path) -> MediaInfo:
    path = Path(path)
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=60, check=True,
        )
        data = json.loads(res.stdout or "{}")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as e:
        raise CutFailedError("Faylni o'qib bo'lmadi (ffprobe).", detail=str(e)) from e
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video" and s.get("disposition", {}).get("attached_pic") != 1), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format", {})
    dur = fmt.get("duration") or (v or {}).get("duration") or (a or {}).get("duration")
    return MediaInfo(
        duration=float(dur) if dur not in (None, "N/A") else None,
        width=int(v["width"]) if v and v.get("width") else None,
        height=int(v["height"]) if v and v.get("height") else None,
        has_video=v is not None,
        has_audio=a is not None,
        size=path.stat().st_size if path.exists() else 0,
        format_name=fmt.get("format_name"),
    )


def _run(args: list[str], *, total_seconds: float | None, on_progress: ProgressCb | None, timeout: int) -> None:
    """FFmpeg'ni ishga tushiradi; `-progress pipe:1` orqali foizni hisoblaydi."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", *args]
    log.debug("ffmpeg %s", " ".join(args))
    started = time.monotonic()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace")
    stderr_tail: deque[str] = deque(maxlen=30)

    import threading

    def _drain_stderr():
        assert proc.stderr is not None
        for line in proc.stderr:
            stderr_tail.append(line.rstrip())

    t = threading.Thread(target=_drain_stderr, daemon=True)
    t.start()
    last_report = 0.0
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if time.monotonic() - started > timeout:
                proc.kill()
                raise CutFailedError("FFmpeg juda uzoq ishladi va to'xtatildi.", detail="timeout")
            if on_progress and total_seconds and line.startswith("out_time_us="):
                try:
                    us = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                pct = max(0.0, min(100.0, us / 1_000_000 / total_seconds * 100))
                if pct - last_report >= 5 or pct >= 99.9:
                    last_report = pct
                    try:
                        on_progress(pct)
                    except Exception:
                        pass
        rc = proc.wait(timeout=max(5, timeout - (time.monotonic() - started)))
    except subprocess.TimeoutExpired as e:
        proc.kill()
        raise CutFailedError("FFmpeg juda uzoq ishladi va to'xtatildi.", detail="timeout") from e
    finally:
        t.join(timeout=2)
    if rc != 0:
        tail = "\n".join(stderr_tail)
        raise CutFailedError(detail=f"ffmpeg exit {rc}: {tail[-800:]}")


def cut(
    src: str | Path,
    dst: str | Path,
    start: float,
    duration: float,
    *,
    mode: str = "precise",
    max_height: int | None = 1080,
    on_progress: ProgressCb | None = None,
    timeout: int = 1800,
) -> MediaInfo:
    """`src` faylidan [start, start+duration] qismini `dst`ga kesadi.

    precise — kadrgacha aniq (H.264/AAC ga qayta kodlanadi, Telegram'da to'g'ridan-to'g'ri ochiladi);
    fast    — qayta kodlamasdan (stream copy), juda tez, lekin kesish nuqtasi kalit kadrga suriladi.
    """
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    info = probe(src)
    if duration <= 0:
        raise CutFailedError("Kesish davomiyligi 0 dan katta bo'lishi kerak.")

    args = ["-ss", f"{max(0.0, start):.3f}", "-i", str(src), "-t", f"{duration:.3f}"]
    if mode == "fast":
        args += ["-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy", "-avoid_negative_ts", "make_zero"]
    elif info.has_video:
        vf = []
        if max_height and info.height and info.height > max_height:
            vf.append(f"scale=-2:{max_height}")
        args += ["-map", "0:v:0", "-map", "0:a:0?"]
        if vf:
            args += ["-vf", ",".join(vf)]
        args += [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ac", "2",
        ]
    else:  # faqat audio
        args += ["-vn", "-c:a", "aac", "-b:a", "160k"]
    if dst.suffix.lower() in (".mp4", ".m4a", ".mov"):
        args += ["-movflags", "+faststart"]
    args.append(str(dst))
    _run(args, total_seconds=duration, on_progress=on_progress, timeout=timeout)
    if not dst.exists() or dst.stat().st_size == 0:
        raise CutFailedError(detail="output file empty")
    return probe(dst)


def remux_to_mp4(src: str | Path, dst: str | Path, *, timeout: int = 1800) -> MediaInfo:
    """To'liq videoni Telegram uchun qulay MP4 konteynerga o'tkazadi (iloji bo'lsa qayta kodlamasdan)."""
    src, dst = Path(src), Path(dst)
    info = probe(src)
    try:
        _run(["-i", str(src), "-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart", str(dst)],
             total_seconds=info.duration, on_progress=None, timeout=timeout)
    except CutFailedError:
        # Kodek MP4 ga mos kelmasa — qayta kodlaymiz
        return cut(src, dst, 0, info.duration or 1, mode="precise", timeout=timeout)
    return probe(dst)


def compress_to_size(
    src: str | Path,
    dst: str | Path,
    target_bytes: int,
    *,
    on_progress: ProgressCb | None = None,
    timeout: int = 3600,
    min_video_kbps: int = 180,
) -> MediaInfo:
    """Faylni `target_bytes` hajmiga sig'adigan qilib siqadi (bitreytni hisoblab)."""
    src, dst = Path(src), Path(dst)
    info = probe(src)
    if not info.duration:
        raise FileTooLargeError(detail="duration unknown")
    audio_kbps = 96
    total_kbps = target_bytes * 8 / 1000 / info.duration * 0.92  # konteyner uchun zaxira
    video_kbps = int(total_kbps - audio_kbps)
    if info.has_video and video_kbps < min_video_kbps:
        raise FileTooLargeError(
            "Video juda uzun — Telegram limitiga sig'dirish uchun sifat juda pasayib ketadi.",
            detail=f"needed {video_kbps}kbps",
        )
    args = ["-i", str(src)]
    if info.has_video:
        height = 720 if video_kbps > 1500 else 480 if video_kbps > 600 else 360
        if info.height and info.height < height:
            height = info.height
        args += [
            "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", f"scale=-2:{height}",
            "-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{video_kbps}k",
            "-maxrate", f"{int(video_kbps * 1.15)}k", "-bufsize", f"{video_kbps * 2}k", "-pix_fmt", "yuv420p",
        ]
    else:
        args += ["-vn"]
    args += ["-c:a", "aac", "-b:a", f"{audio_kbps}k", "-ac", "2", "-movflags", "+faststart", str(dst)]
    _run(args, total_seconds=info.duration, on_progress=on_progress, timeout=timeout)
    out = probe(dst)
    if out.size > target_bytes:
        raise FileTooLargeError(detail=f"compressed size {out.size} > {target_bytes}")
    return out


def make_test_video(path: str | Path, seconds: int = 10, height: int = 240) -> Path:
    """Testlar uchun sun'iy video (rangli kadrlar + ovoz) yaratadi."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size={height * 16 // 9}x{height}:rate=25",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
            # -g 25: har soniyada kalit kadr (veb-videolardagi kabi)
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "25", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path),
        ],
        check=True, capture_output=True, timeout=120,
    )
    return path
