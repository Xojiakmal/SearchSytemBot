"""Loglash: konsol + aylanuvchi (rotating) log fayllar.

Fayllar (data/logs/, <component> = bot | api | worker | beat):
  <component>.log         - barcha jarayonlar (INFO va undan yuqori)
  <component>.errors.log  - faqat xatolar (ERROR+)
  <component>.jobs.log    - yuklash / kesish / qidiruv hodisalari, JSON qatorlar ko'rinishida
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
from datetime import datetime, timezone

from app.config import get_settings

JOBS_LOGGER = "app.jobs"
_configured = False


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "pid": record.process,
            "msg": record.getMessage(),
        }
        extra = getattr(record, "data", None)
        if isinstance(extra, dict):
            payload.update(extra)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(component: str = "app") -> None:
    """Jarayon boshida bir marta chaqiriladi (bot, api, worker)."""
    global _configured
    if _configured:
        return
    settings = get_settings()
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    level = getattr(logging, settings.log_level.upper(), logging.INFO)

    text_fmt = logging.Formatter(
        f"%(asctime)s | %(levelname)-7s | {component}:%(process)d | %(name)s | %(message)s"
    )
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)

    console = logging.StreamHandler()
    console.setFormatter(text_fmt)
    root.addHandler(console)

    def rotating(suffix: str, lvl: int, fmt: logging.Formatter) -> logging.Handler:
        # Har bir komponent (bot / api / worker) o'z fayliga yozadi: data/logs/<component>.<suffix>
        h = logging.handlers.RotatingFileHandler(
            settings.log_dir / f"{component}.{suffix}",
            maxBytes=10 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        h.setLevel(lvl)
        h.setFormatter(fmt)
        return h

    root.addHandler(rotating("log", level, text_fmt))
    root.addHandler(rotating("errors.log", logging.ERROR, text_fmt))

    jobs = logging.getLogger(JOBS_LOGGER)
    jobs.setLevel(logging.INFO)
    jobs.addHandler(rotating("jobs.log", logging.INFO, JsonFormatter()))

    # Shovqinli kutubxonalarni pasaytiramiz
    for noisy in ("httpx", "httpcore", "urllib3", "aiogram.event", "anthropic", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    _configured = True


def log_job_event(kind: str, message: str, level: int = logging.INFO, **data) -> None:
    """Strukturali hodisa: jobs.log ga JSON qator bo'lib yoziladi."""
    logging.getLogger(JOBS_LOGGER).log(level, message, extra={"data": {"event": kind, **data}})
