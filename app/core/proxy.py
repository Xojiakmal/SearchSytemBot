"""Bloklashga qarshi himoya: proksi rotatsiyasi va User-Agent almashtirish.

Proksilar `PROXIES` (vergul bilan) yoki `PROXY_FILE` (har qatorda bitta) orqali beriladi:
  http://user:pass@1.2.3.4:8080, socks5://5.6.7.8:1080

Holat (muvaffaqiyatsizliklar soni, "sovutish" muddati) Redis'da saqlanadi, shuning uchun
barcha worker jarayonlari bir xil ma'lumotni ko'radi. Redis bo'lmasa — xotirada.
"""

from __future__ import annotations

import itertools
import logging
import random
import threading
import time
from pathlib import Path

from app.config import Settings, get_settings

log = logging.getLogger(__name__)

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36 Edg/142.0.0.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 15_2) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:146.0) Gecko/20100101 Firefox/146.0",
    "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:146.0) Gecko/20100101 Firefox/146.0",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 14; SM-S928B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Mobile Safari/537.36",
]


def random_user_agent() -> str:
    return random.choice(USER_AGENTS)


class _MemoryState:
    def __init__(self):
        self._fails: dict[str, int] = {}
        self._cool: dict[str, float] = {}
        self._lock = threading.Lock()

    def fail(self, proxy: str) -> int:
        with self._lock:
            self._fails[proxy] = self._fails.get(proxy, 0) + 1
            return self._fails[proxy]

    def reset(self, proxy: str) -> None:
        with self._lock:
            self._fails.pop(proxy, None)
            self._cool.pop(proxy, None)

    def cool_down(self, proxy: str, seconds: int) -> None:
        with self._lock:
            self._cool[proxy] = time.time() + seconds
            self._fails.pop(proxy, None)

    def is_cooling(self, proxy: str) -> bool:
        with self._lock:
            return self._cool.get(proxy, 0) > time.time()

    def stats(self, proxy: str) -> dict:
        with self._lock:
            return {"fails": self._fails.get(proxy, 0), "cooldown_until": self._cool.get(proxy)}


class _RedisState:
    def __init__(self, client, prefix: str = "proxy:"):
        self.r = client
        self.prefix = prefix

    def fail(self, proxy: str) -> int:
        key = f"{self.prefix}fail:{proxy}"
        n = self.r.incr(key)
        self.r.expire(key, 3600)
        return int(n)

    def reset(self, proxy: str) -> None:
        self.r.delete(f"{self.prefix}fail:{proxy}", f"{self.prefix}cool:{proxy}")

    def cool_down(self, proxy: str, seconds: int) -> None:
        self.r.set(f"{self.prefix}cool:{proxy}", "1", ex=max(1, seconds))
        self.r.delete(f"{self.prefix}fail:{proxy}")

    def is_cooling(self, proxy: str) -> bool:
        return bool(self.r.exists(f"{self.prefix}cool:{proxy}"))

    def stats(self, proxy: str) -> dict:
        ttl = self.r.ttl(f"{self.prefix}cool:{proxy}")
        return {
            "fails": int(self.r.get(f"{self.prefix}fail:{proxy}") or 0),
            "cooldown_until": time.time() + ttl if ttl and ttl > 0 else None,
        }


class ProxyPool:
    """Round-robin proksi hovuzi: ishlamay qolgan proksi vaqtincha chetlatiladi."""

    def __init__(self, proxies: list[str], *, fail_threshold: int = 3, cooldown: int = 300, state=None):
        self.proxies = list(dict.fromkeys(p.strip() for p in proxies if p.strip()))
        self.fail_threshold = fail_threshold
        self.cooldown = cooldown
        self.state = state or _MemoryState()
        self._cycle = itertools.cycle(self.proxies) if self.proxies else None
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.proxies)

    def get(self, exclude: set[str] | None = None) -> str | None:
        """Keyingi sog'lom proksini qaytaradi. Proksi sozlanmagan bo'lsa None (to'g'ridan-to'g'ri ulanish)."""
        if not self._cycle:
            return None
        exclude = exclude or set()
        with self._lock:
            for _ in range(len(self.proxies)):
                p = next(self._cycle)
                if p in exclude:
                    continue
                try:
                    cooling = self.state.is_cooling(p)
                except Exception:  # Redis ishlamasa ham ishlashda davom etamiz
                    cooling = False
                if not cooling:
                    return p
        # Hammasi "sovutilmoqda" — eng yaxshi variant: tasodifiy (to'liq to'xtab qolmaslik uchun)
        candidates = [p for p in self.proxies if p not in exclude] or self.proxies
        return random.choice(candidates)

    def report_failure(self, proxy: str | None, *, hard: bool = False) -> None:
        if not proxy:
            return
        try:
            n = self.state.fail(proxy)
            if hard or n >= self.fail_threshold:
                self.state.cool_down(proxy, self.cooldown)
                log.warning("Proksi vaqtincha chetlatildi (%ss): %s", self.cooldown, mask_proxy(proxy))
        except Exception:
            log.exception("Proksi holatini yangilab bo'lmadi")

    def report_success(self, proxy: str | None) -> None:
        if not proxy:
            return
        try:
            self.state.reset(proxy)
        except Exception:
            pass

    def snapshot(self) -> list[dict]:
        out = []
        for p in self.proxies:
            try:
                st = self.state.stats(p)
                cooling = self.state.is_cooling(p)
            except Exception:
                st, cooling = {}, False
            out.append({"proxy": mask_proxy(p), "healthy": not cooling, **st})
        return out


def mask_proxy(proxy: str) -> str:
    """Loglarda parolni ko'rsatmaslik uchun."""
    if "@" in proxy:
        scheme, _, rest = proxy.partition("://")
        creds, _, host = rest.rpartition("@")
        user = creds.split(":", 1)[0]
        return f"{scheme}://{user}:***@{host}"
    return proxy


def load_proxies(settings: Settings) -> list[str]:
    proxies = list(settings.proxies)
    if settings.proxy_file:
        path = Path(settings.proxy_file)
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    proxies.append(line)
        else:
            log.warning("PROXY_FILE topilmadi: %s", path)
    return proxies


_pool: ProxyPool | None = None
_pool_lock = threading.Lock()


def get_proxy_pool() -> ProxyPool:
    global _pool
    with _pool_lock:
        if _pool is None:
            s = get_settings()
            state = None
            try:
                from app.core.cache import get_redis

                r = get_redis()
                if r is not None:
                    state = _RedisState(r)
            except Exception:
                state = None
            _pool = ProxyPool(load_proxies(s), fail_threshold=s.proxy_fail_threshold, cooldown=s.proxy_cooldown_seconds, state=state)
            if _pool.enabled:
                log.info("Proksi hovuzi: %d ta proksi", len(_pool.proxies))
        return _pool
