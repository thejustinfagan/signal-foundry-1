"""Phase 4 rate limiter + cache unit tests."""

from __future__ import annotations

import asyncio
import time

import pytest

from src.foundry.cache.redis_cache import MemoryCache, get_cache, reset_cache
from src.foundry.ratelimit import MemoryTokenBucket, get_rate_limiter, reset_rate_limiters
from src.foundry.prometheus_metrics import render_prometheus_text


class TestMemoryTokenBucket:
    @pytest.mark.asyncio
    async def test_acquire_within_capacity(self):
        b = MemoryTokenBucket(rate=100.0, capacity=5.0, name="t1")
        assert await b.try_acquire(3.0) is True
        assert await b.try_acquire(3.0) is False  # only 2 left
        assert await b.try_acquire(2.0) is True

    @pytest.mark.asyncio
    async def test_refill_over_time(self):
        b = MemoryTokenBucket(rate=50.0, capacity=1.0, name="t2")
        assert await b.try_acquire(1.0) is True
        assert await b.try_acquire(1.0) is False
        await asyncio.sleep(0.05)
        assert await b.try_acquire(1.0) is True

    @pytest.mark.asyncio
    async def test_acquire_blocks_then_succeeds(self):
        b = MemoryTokenBucket(rate=100.0, capacity=1.0, name="t3")
        await b.acquire(1.0)
        t0 = time.monotonic()
        await b.acquire(1.0)
        assert time.monotonic() - t0 < 1.0

    def test_get_rate_limiter_memory(self):
        reset_rate_limiters()
        lim = get_rate_limiter("sec_edgar", rate=8.0, redis_url="")
        assert lim is not None
        reset_rate_limiters()


class TestMemoryCache:
    def test_get_set_ttl(self):
        c = MemoryCache(default_ttl_sec=60)
        c.set("k", {"a": 1})
        assert c.get("k") == {"a": 1}
        c.delete("k")
        assert c.get("k") is None

    def test_get_cache_memory_fallback(self):
        reset_cache()
        c = get_cache(redis_url="")
        c.set("x", 42)
        assert c.get("x") == 42
        reset_cache()


class TestPrometheus:
    def test_render_text(self):
        body, ctype = render_prometheus_text()
        assert "foundry" in body.lower() or "jobs" in body.lower()
        assert "text" in ctype
