"""Ma'lumotlar bazasi ulanishlari: PostgreSQL (metadata) va SQLite (katalog).

Engine'lar jarayon ichida "dangasa" (lazy) yaratiladi — Celery prefork bolalari
o'z ulanishlarini oladi (fork'dan keyin `reset_engines()` chaqiriladi).
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings

log = logging.getLogger(__name__)

_lock = threading.Lock()
_meta_engine: Engine | None = None
_meta_factory: sessionmaker | None = None
_catalog_engine: Engine | None = None
_catalog_factory: sessionmaker | None = None


def _make_engine(url: str) -> Engine:
    kwargs: dict = {"pool_pre_ping": True, "future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    else:
        kwargs.update(pool_size=5, max_overflow=10, pool_recycle=1800)
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()
    return engine


def meta_engine() -> Engine:
    global _meta_engine, _meta_factory
    with _lock:
        if _meta_engine is None:
            _meta_engine = _make_engine(get_settings().database_url)
            _meta_factory = sessionmaker(_meta_engine, expire_on_commit=False)
        return _meta_engine


def catalog_engine() -> Engine:
    global _catalog_engine, _catalog_factory
    with _lock:
        if _catalog_engine is None:
            path = get_settings().catalog_db_path
            path.parent.mkdir(parents=True, exist_ok=True)
            _catalog_engine = _make_engine(f"sqlite:///{path}")
            _catalog_factory = sessionmaker(_catalog_engine, expire_on_commit=False)
        return _catalog_engine


@contextmanager
def meta_session() -> Iterator[Session]:
    meta_engine()
    assert _meta_factory is not None
    session = _meta_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def catalog_session() -> Iterator[Session]:
    catalog_engine()
    assert _catalog_factory is not None
    session = _catalog_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db(seed_catalog: bool = True) -> None:
    """Jadvallarni yaratadi (mavjud bo'lsa tegmaydi) va katalogni boshlang'ich ma'lumot bilan to'ldiradi."""
    from app.db.catalog import CatalogBase, seed_default_catalog
    from app.db.models import Base

    Base.metadata.create_all(meta_engine())
    CatalogBase.metadata.create_all(catalog_engine())
    if seed_catalog:
        seed_default_catalog()


def reset_engines() -> None:
    """Fork'dan keyin yoki testlarda engine'larni qayta yaratish uchun."""
    global _meta_engine, _meta_factory, _catalog_engine, _catalog_factory
    with _lock:
        for eng in (_meta_engine, _catalog_engine):
            if eng is not None:
                eng.dispose(close=False)
        _meta_engine = _meta_factory = _catalog_engine = _catalog_factory = None


def db_ping() -> tuple[bool, str]:
    try:
        with meta_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, meta_engine().dialect.name
    except Exception as e:
        return False, str(e)[:200]
