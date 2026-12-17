"""Celery ilovasi: Redis navbati orqali bir vaqtning o'zida ko'p so'rovlarni qayta ishlash.

Navbatlar:
  search  — qidiruv va katalogni avtomatik yig'ish (tarmoqqa bog'liq, yengil)
  media   — yuklash va kesish (og'ir: disk, CPU, tarmoq)
  celery  — xizmat vazifalari (tozalash, monitoring)
"""

from __future__ import annotations

from celery import Celery
from celery.signals import setup_logging as celery_setup_logging
from celery.signals import worker_process_init
from kombu import Queue

from app.config import get_settings

settings = get_settings()

celery_app = Celery("searching_system", broker=settings.broker_url, include=["app.worker.tasks"])
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_ignore_result=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    worker_max_tasks_per_child=50,
    broker_connection_retry_on_startup=True,
    broker_transport_options={"visibility_timeout": 2 * 60 * 60},
    task_time_limit=50 * 60,
    task_soft_time_limit=45 * 60,
    task_default_queue="celery",
    task_queues=(Queue("search"), Queue("media"), Queue("celery")),
    task_routes={
        "app.worker.tasks.search_task": {"queue": "search"},
        "app.worker.tasks.crawl_directions_task": {"queue": "search"},
        "app.worker.tasks.media_task": {"queue": "media"},
    },
    beat_schedule={
        "crawl-directions": {"task": "app.worker.tasks.crawl_directions_task", "schedule": 30 * 60},
        "cleanup-files": {"task": "app.worker.tasks.cleanup_task", "schedule": 15 * 60},
        "system-snapshot": {"task": "app.worker.tasks.snapshot_task", "schedule": 60},
    },
    task_always_eager=settings.celery_always_eager,
    task_eager_propagates=False,
)


@celery_setup_logging.connect
def _configure_logging(**_kwargs):
    # Celery root logger'ni o'zgartirmasin — bizning konfiguratsiya ishlatiladi
    import sys

    from app.logging_setup import setup_logging

    component = "beat" if "beat" in sys.argv else "worker"
    setup_logging(component)


@worker_process_init.connect
def _reset_after_fork(**_kwargs):
    # Prefork bolalari ota jarayonning DB/Redis ulanishlarini ishlatmasligi kerak
    from app.core import cache
    from app.db.session import reset_engines

    reset_engines()
    cache._redis_checked = False
    cache._redis = None
