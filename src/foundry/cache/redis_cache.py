"""
L2 cache interface — memory always available; Redis optional.

Used to back Task 1 skill result cache and other shared state without
requiring Redis in single-node / offline tests.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Optional, Protocol

from src.shared.logger import get_logger

logger = get_logger("foundry.cache")


class CacheBackend(Protocol):
    def get(self, key: str) -> Optional[Any]:
        ...

    def set(self, key: str, value: Any, ttl_sec: Optional[float] = None) -> None:
        ...

    def delete(self, key: str) -> None:
        ...


class MemoryCache:
    """Thread-safe in-process TTL cache."""

    def __init__(self, default_ttl_sec: float = 3600.0, max_items: int = 2048) -> None:
        self.default_ttl_sec = default_ttl_sec
        self.max_items = max_items
        self._data: dict[str, tuple[Any, float]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Optional[Any]:
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            value, expires = item
            if expires and time.time() > expires:
                del self._data[key]
                return None
            return value

    def set(self, key: str, value: Any, ttl_sec: Optional[float] = None) -> None:
        ttl = self.default_ttl_sec if ttl_sec is None else float(ttl_sec)
        expires = time.time() + ttl if ttl > 0 else 0.0
        with self._lock:
            if len(self._data) >= self.max_items and key not in self._data:
                # Drop an arbitrary expired or first key
                drop = next(iter(self._data))
                del self._data[drop]
            self._data[key] = (value, expires)

    def delete(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


class RedisCache:
    """Thin Redis string cache with JSON values; falls back to memory on error."""

    def __init__(
        self,
        redis_url: str,
        *,
        default_ttl_sec: float = 3600.0,
        key_prefix: str = "foundry:cache:",
    ) -> None:
        self.redis_url = redis_url
        self.default_ttl_sec = default_ttl_sec
        self.key_prefix = key_prefix
        self._client = None
        self._fallback = MemoryCache(default_ttl_sec=default_ttl_sec)

    def _client_sync(self):
        if self._client is not None:
            return self._client
        try:
            import redis  # type: ignore[import-untyped]

            self._client = redis.from_url(self.redis_url, decode_responses=True)
            self._client.ping()
            return self._client
        except Exception as e:
            logger.warning("redis_cache_unavailable", error=str(e)[:120])
            return None

    def _k(self, key: str) -> str:
        return f"{self.key_prefix}{key}"

    def get(self, key: str) -> Optional[Any]:
        client = self._client_sync()
        if client is None:
            return self._fallback.get(key)
        try:
            raw = client.get(self._k(key))
            if raw is None:
                return None
            return json.loads(raw)
        except Exception as e:
            logger.warning("redis_cache_get_error", error=str(e)[:120])
            return self._fallback.get(key)

    def set(self, key: str, value: Any, ttl_sec: Optional[float] = None) -> None:
        ttl = int(self.default_ttl_sec if ttl_sec is None else ttl_sec)
        client = self._client_sync()
        self._fallback.set(key, value, ttl_sec=ttl)
        if client is None:
            return
        try:
            payload = json.dumps(value, default=str)
            if ttl > 0:
                client.setex(self._k(key), ttl, payload)
            else:
                client.set(self._k(key), payload)
        except Exception as e:
            logger.warning("redis_cache_set_error", error=str(e)[:120])

    def delete(self, key: str) -> None:
        self._fallback.delete(key)
        client = self._client_sync()
        if client is None:
            return
        try:
            client.delete(self._k(key))
        except Exception as e:
            logger.warning("redis_cache_del_error", error=str(e)[:120])


_cache: Optional[CacheBackend] = None


def get_cache(redis_url: Optional[str] = None) -> CacheBackend:
    """Process-global cache: Redis when URL available, else memory."""
    global _cache
    if _cache is not None and redis_url is None:
        return _cache

    if redis_url is None:
        try:
            from src.config import get_settings

            redis_url = getattr(get_settings(), "foundry_redis_url", "") or ""
        except Exception:
            redis_url = ""

    if redis_url:
        _cache = RedisCache(redis_url)
    else:
        _cache = MemoryCache()
    return _cache


def reset_cache() -> None:
    global _cache
    _cache = None
