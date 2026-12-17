"""Monitoring: tizim holati, resurslar sarfi, navbatlar va Prometheus metrikalari."""

from __future__ import annotations

import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any

import psutil

from app.config import get_settings
from app.core.cache import get_redis
from app.core.ffmpeg import ffmpeg_available

log = logging.getLogger(__name__)

QUEUES = ("search", "media", "celery")
_dir_size_cache: tuple[float, float] = (0.0, 0.0)


def dir_size_mb(path: Path, ttl: int = 60) -> float:
    """Katalog hajmi (MB); og'ir amal bo'lgani uchun 60 soniya keshlanadi."""
    global _dir_size_cache
    ts, val = _dir_size_cache
    if time.time() - ts < ttl:
        return val
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    val = round(total / 1024 / 1024, 1)
    _dir_size_cache = (time.time(), val)
    return val


def system_stats() -> dict[str, Any]:
    s = get_settings()
    vm = psutil.virtual_memory()
    du = shutil.disk_usage(s.data_dir)
    proc = psutil.Process()
    return {
        "cpu_percent": psutil.cpu_percent(interval=0.2),
        "cpu_count": psutil.cpu_count(),
        "load_avg": [round(x, 2) for x in os.getloadavg()] if hasattr(os, "getloadavg") else None,
        "mem_percent": vm.percent,
        "mem_used_mb": round(vm.used / 1024 / 1024, 1),
        "mem_total_mb": round(vm.total / 1024 / 1024, 1),
        "disk_percent": round(du.used / du.total * 100, 1),
        "disk_free_mb": round(du.free / 1024 / 1024, 1),
        "disk_total_mb": round(du.total / 1024 / 1024, 1),
        "data_dir_mb": dir_size_mb(s.data_dir),
        "process_rss_mb": round(proc.memory_info().rss / 1024 / 1024, 1),
        "uptime_seconds": int(time.time() - psutil.boot_time()),
    }


def queue_lengths() -> dict[str, int | None]:
    r = get_redis()
    if r is None:
        return {q: None for q in QUEUES}
    out: dict[str, int | None] = {}
    for q in QUEUES:
        try:
            out[q] = int(r.llen(q))
        except Exception:
            out[q] = None
    return out


def worker_status(timeout: float = 1.5) -> dict[str, Any]:
    """Celery worker'lariga ping yuboradi."""
    try:
        from app.worker.celery_app import celery_app

        if celery_app.conf.task_always_eager:
            return {"online": 0, "workers": [], "mode": "eager"}
        insp = celery_app.control.inspect(timeout=timeout)
        ping = insp.ping() or {}
        active = insp.active() or {}
        return {
            "online": len(ping),
            "workers": sorted(ping.keys()),
            "active_tasks": {w: len(t) for w, t in active.items()},
        }
    except Exception as e:
        return {"online": 0, "workers": [], "error": str(e)[:200]}


def health(check_workers: bool = False) -> dict[str, Any]:
    from app.db.session import db_ping

    s = get_settings()
    checks: dict[str, Any] = {}
    ok_db, db_info = db_ping()
    checks["database"] = {"ok": ok_db, "info": db_info}
    r = get_redis()
    try:
        checks["redis"] = {"ok": bool(r and r.ping())}
    except Exception as e:
        checks["redis"] = {"ok": False, "info": str(e)[:200]}
    try:
        from app.db.catalog import list_directions

        checks["catalog"] = {"ok": True, "directions": len(list_directions())}
    except Exception as e:
        checks["catalog"] = {"ok": False, "info": str(e)[:200]}
    checks["ffmpeg"] = {"ok": ffmpeg_available()}
    free_mb = shutil.disk_usage(s.data_dir).free / 1024 / 1024
    checks["disk"] = {"ok": free_mb >= s.min_free_disk_mb, "free_mb": round(free_mb)}
    if check_workers:
        ws = worker_status()
        checks["workers"] = {"ok": ws.get("online", 0) > 0 or ws.get("mode") == "eager", **ws}
    required = ["database", "catalog", "ffmpeg", "disk"]
    status = "ok" if all(checks[k]["ok"] for k in required) else "fail"
    if status == "ok" and not checks["redis"]["ok"] and not s.celery_always_eager:
        status = "degraded"
    return {"status": status, "checks": checks}


# ------------------------------------------------------------------ Prometheus
class AppCollector:
    """/metrics so'ralganda DB va tizimdan qiymatlarni o'qiydigan kolektor (ko'p jarayonli muhitda ham to'g'ri)."""

    def collect(self):
        from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

        from app.db import repo

        try:
            st = repo.stats(window_hours=24)
        except Exception:
            log.exception("stats() xatosi")
            st = {}
        jobs = CounterMetricFamily("searching_jobs", "Yuklash/kesish vazifalari soni (holat bo'yicha)", labels=["status"])
        for status, n in (st.get("jobs_by_status") or {}).items():
            jobs.add_metric([status], n)
        yield jobs
        searches = CounterMetricFamily("searching_searches", "Qidiruvlar soni (holat bo'yicha)", labels=["status"])
        for status, n in (st.get("searches_by_status") or {}).items():
            searches.add_metric([status], n)
        yield searches
        errors = GaugeMetricFamily("searching_job_errors_24h", "Oxirgi 24 soatdagi xatolar (kod bo'yicha)", labels=["code"])
        for code, n in (st.get("errors_by_code_window") or {}).items():
            errors.add_metric([code], n)
        yield errors
        vids = GaugeMetricFamily("searching_videos_indexed", "Indekslangan videolar (platforma bo'yicha)", labels=["platform"])
        for p, n in (st.get("videos_by_platform") or {}).items():
            vids.add_metric([p], n)
        yield vids
        yield GaugeMetricFamily("searching_users_total", "Foydalanuvchilar soni", value=st.get("users_total", 0))
        yield GaugeMetricFamily("searching_jobs_active", "Hozir bajarilayotgan vazifalar", value=st.get("jobs_active", 0))
        if st.get("avg_job_seconds_window") is not None:
            yield GaugeMetricFamily("searching_job_avg_seconds_24h", "Vazifaning o'rtacha davomiyligi",
                                    value=st["avg_job_seconds_window"])
        if st.get("avg_search_seconds_window") is not None:
            yield GaugeMetricFamily("searching_search_avg_seconds_24h", "Qidiruvning o'rtacha davomiyligi",
                                    value=st["avg_search_seconds_window"])
        q = GaugeMetricFamily("searching_queue_length", "Navbatdagi vazifalar", labels=["queue"])
        for name, n in queue_lengths().items():
            if n is not None:
                q.add_metric([name], n)
        yield q
        try:
            sysst = system_stats()
        except Exception:
            sysst = {}
        for key, help_ in (("cpu_percent", "CPU yuklanishi %"), ("mem_percent", "RAM band %"),
                           ("disk_percent", "Disk band %"), ("disk_free_mb", "Diskdagi bo'sh joy MB"),
                           ("data_dir_mb", "data/ katalog hajmi MB")):
            if key in sysst:
                yield GaugeMetricFamily(f"searching_system_{key}", help_, value=sysst[key])


def render_metrics() -> tuple[bytes, str]:
    from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest

    registry = CollectorRegistry()
    registry.register(AppCollector())
    return generate_latest(registry), CONTENT_TYPE_LATEST
