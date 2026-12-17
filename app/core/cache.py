"""Redis yordamchilari: kesh, foydalanuvchi limitlari (rate limit).

Redis mavjud bo'lmasa (masalan, testlarda) xotiradagi zaxira ishlatiladi.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

from app.config import get_settings

log = logging.getLogger(__name__)

_redis = None
_redis_checked = False
_lock = threading.Lock()


def get_redis():
    """Sinxron Redis klient (yoki ulanib bo'lmasa None)."""
    global _redis, _redis_checked
    with _lock:
        if _redis_checked:
            return _redis
        _redis_checked = True
        url = get_settings().redis_url
        if not url or url.startswith("memory://"):
            return None
        try:
            import redis

            client = redis.Redis.from_url(url, decode_responses=True, socket_timeout=5, socket_connect_timeout=3)
            client.ping()
            _redis = client
        except Exception as e:  # pragma: no cover - muhitga bog'liq
            log.warning("Redis'ga ulanib bo'lmadi (%s) — xotiradagi kesh ishlatiladi", e)
            _redis = None
        return _redis


def set_redis(client) -> None:
    """Testlar uchun: tayyor klientni (masalan, fakeredis) o'rnatish."""
    global _redis, _redis_checked
    with _lock:
        _redis, _redis_checked = client, True


class _MemoryCache:
    def __init__(self):
        self._data: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> str | None:
        with self._lock:
            item = self._data.get(key)
            if not item:
                return None
            exp, val = item
            if exp and exp < time.time():
                self._data.pop(key, None)
                return None
            return val

    def set(self, key: str, value: str, ttl: int) -> None:
        with self._lock:
            self._data[key] = (time.time() + ttl if ttl else 0, value)

    def incr_window(self, key: str, window: int) -> int:
        with self._lock:
            exp, val = self._data.get(key, (0, "0"))
            if exp and exp < time.time():
                val = "0"
                exp = 0
            n = int(val) + 1
            self._data[key] = (exp or time.time() + window, str(n))
            return n


_memory = _MemoryCache()


def cache_get_json(key: str) -> Any | None:
    r = get_redis()
    try:
        raw = r.get(key) if r is not None else _memory.get(key)
    except Exception:
        raw = None
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def cache_set_json(key: str, value: Any, ttl: int) -> None:
    raw = json.dumps(value, ensure_ascii=False, default=str)
    r = get_redis()
    try:
        if r is not None:
            r.set(key, raw, ex=ttl)
        else:
            _memory.set(key, raw, ttl)
    except Exception:
        log.debug("Keshga yozib bo'lmadi: %s", key)


def hit_rate_limit(user_key: str, limit: int, window: int = 60) -> bool:
    """True qaytarsa — limit oshib ketgan. Belgilangan oyna ichida so'rovlarni sanaydi."""
    if limit <= 0:
        return False
    key = f"rl:{user_key}:{int(time.time() // window)}"
    r = get_redis()
    try:
        if r is not None:
            n = r.incr(key)
            if n == 1:
                r.expire(key, window + 1)
        else:
            n = _memory.incr_window(key, window)
    except Exception:
        return False
    return int(n) > limit
