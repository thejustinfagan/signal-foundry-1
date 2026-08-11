"""Cache backends for Foundry (memory L1 + optional Redis L2)."""

from __future__ import annotations

from typing import Optional

from src.foundry.cache.redis_cache import CacheBackend, MemoryCache, RedisCache, get_cache

__all__ = ["CacheBackend", "MemoryCache", "RedisCache", "get_cache"]
