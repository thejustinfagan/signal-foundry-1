"""
Token-bucket rate limiter — in-process default, optional Redis backend.

Used for SEC multi-worker coordination and generic service caps.
"""

from __future__ import annotations

import asyncio
import time
from typing import Optional, Protocol

from src.shared.logger import get_logger

logger = get_logger("foundry.ratelimit")


class RateLimiter(Protocol):
    """Async rate limiter protocol."""

    async def acquire(self, tokens: float = 1.0) -> None:
        """Block until ``tokens`` are available."""
        ...

    async def try_acquire(self, tokens: float = 1.0) -> bool:
        """Non-blocking; return False if not enough tokens."""
        ...


class MemoryTokenBucket:
    """Process-local token bucket."""

    def __init__(
        self,
        *,
        rate: float = 8.0,
        capacity: Optional[float] = None,
        name: str = "default",
    ) -> None:
        self.rate = max(0.01, float(rate))
        self.capacity = float(capacity if capacity is not None else max(rate, 1.0))
        self.name = name
        self._tokens = self.capacity
        self._updated = time.monotonic()
        self._lock = asyncio.Lock()

    def _refill(self) -> None:
        now = time.monotonic()
        elapsed = now - self._updated
        self._updated = now
        self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)

    async def acquire(self, tokens: float = 1.0) -> None:
        need = float(tokens)
        while True:
            async with self._lock:
                self._refill()
                if self._tokens >= need:
                    self._tokens -= need
                    return
                deficit = need - self._tokens
                wait = deficit / self.rate
            await asyncio.sleep(min(wait, 1.0))

    async def try_acquire(self, tokens: float = 1.0) -> bool:
        need = float(tokens)
        async with self._lock:
            self._refill()
            if self._tokens >= need:
                self._tokens -= need
                return True
            return False


class RedisTokenBucket:
    """Distributed token bucket via Redis Lua (best-effort).

    Falls back to MemoryTokenBucket behavior on Redis errors so callers never hang forever.
    """

    # Simple key: tokens + last update timestamp
    _LUA = """
    local key = KEYS[1]
    local rate = tonumber(ARGV[1])
    local capacity = tonumber(ARGV[2])
    local now = tonumber(ARGV[3])
    local need = tonumber(ARGV[4])
    local data = redis.call('HMGET', key, 'tokens', 'ts')
    local tokens = tonumber(data[1])
    local ts = tonumber(data[2])
    if tokens == nil then tokens = capacity end
    if ts == nil then ts = now end
    local elapsed = math.max(0, now - ts)
    tokens = math.min(capacity, tokens + elapsed * rate)
    if tokens < need then
      redis.call('HMSET', key, 'tokens', tokens, 'ts', now)
      redis.call('PEXPIRE', key, 60000)
      return {0, tokens}
    end
    tokens = tokens - need
    redis.call('HMSET', key, 'tokens', tokens, 'ts', now)
    redis.call('PEXPIRE', key, 60000)
    return {1, tokens}
    """

    def __init__(
        self,
        redis_url: str,
        *,
        rate: float = 8.0,
        capacity: Optional[float] = None,
        name: str = "default",
        key_prefix: str = "foundry:rl:",
    ) -> None:
        self.redis_url = redis_url
        self.rate = max(0.01, float(rate))
        self.capacity = float(capacity if capacity is not None else max(rate, 1.0))
        self.name = name
        self.key = f"{key_prefix}{name}"
        self._client = None
        self._fallback = MemoryTokenBucket(rate=self.rate, capacity=self.capacity, name=f"{name}:fb")

    async def _client_or_none(self):
        if self._client is not None:
            return self._client
        try:
            import redis.asyncio as redis_async  # type: ignore[import-untyped]

            self._client = redis_async.from_url(self.redis_url, decode_responses=True)
            return self._client
        except Exception as e:
            logger.warning("redis_ratelimit_unavailable", error=str(e)[:120])
            return None

    async def try_acquire(self, tokens: float = 1.0) -> bool:
        client = await self._client_or_none()
        if client is None:
            return await self._fallback.try_acquire(tokens)
        try:
            now = time.time()
            result = await client.eval(
                self._LUA,
                1,
                self.key,
                str(self.rate),
                str(self.capacity),
                str(now),
                str(float(tokens)),
            )
            ok = int(result[0]) == 1
            return ok
        except Exception as e:
            logger.warning("redis_ratelimit_error", error=str(e)[:120])
            return await self._fallback.try_acquire(tokens)

    async def acquire(self, tokens: float = 1.0) -> None:
        while True:
            if await self.try_acquire(tokens):
                return
            await asyncio.sleep(1.0 / self.rate)


_limiters: dict[str, RateLimiter] = {}


def get_rate_limiter(
    name: str = "default",
    *,
    rate: Optional[float] = None,
    capacity: Optional[float] = None,
    redis_url: Optional[str] = None,
) -> RateLimiter:
    """Return a named limiter (memory or Redis based on settings/URL)."""
    if name in _limiters and rate is None and redis_url is None:
        return _limiters[name]

    if redis_url is None:
        try:
            from src.config import get_settings

            settings = get_settings()
            redis_url = getattr(settings, "foundry_redis_url", "") or ""
            if rate is None:
                rate = float(getattr(settings, "foundry_sec_rps", 8.0) or 8.0)
        except Exception:
            redis_url = ""
            if rate is None:
                rate = 8.0
    if rate is None:
        rate = 8.0

    if redis_url:
        limiter: RateLimiter = RedisTokenBucket(
            redis_url, rate=rate, capacity=capacity, name=name
        )
    else:
        limiter = MemoryTokenBucket(rate=rate, capacity=capacity, name=name)
    _limiters[name] = limiter
    return limiter


def reset_rate_limiters() -> None:
    """Clear process registry (tests)."""
    _limiters.clear()
