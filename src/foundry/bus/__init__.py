"""
Swappable EventBus backends for Foundry workers.

Default: in-process asyncio queue (single-node).
Optional: Redis Streams stub behind FOUNDRY_BUS=redis.
"""

from __future__ import annotations

from typing import Optional

from src.foundry.bus.memory import MemoryEventBus
from src.foundry.bus.protocol import BusMessage, EventBus

_bus: Optional[EventBus] = None


def get_event_bus(backend: Optional[str] = None) -> EventBus:
    """Return the process-global EventBus (lazily created).

    ``backend`` overrides settings: ``memory`` (default) or ``redis``.
    """
    global _bus
    if _bus is not None and backend is None:
        return _bus

    if backend is None:
        try:
            from src.config import get_settings

            backend = getattr(get_settings(), "foundry_bus", "memory") or "memory"
        except Exception:
            backend = "memory"

    backend = str(backend).strip().lower()
    if backend in ("redis", "redis_streams", "redis-streams"):
        from src.foundry.bus.redis_streams import RedisStreamsEventBus

        bus: EventBus = RedisStreamsEventBus()
    else:
        bus = MemoryEventBus()

    if _bus is None or backend is not None:
        _bus = bus
    return _bus


def reset_event_bus() -> None:
    """Drop the process-global bus (tests only)."""
    global _bus
    _bus = None


__all__ = [
    "BusMessage",
    "EventBus",
    "MemoryEventBus",
    "get_event_bus",
    "reset_event_bus",
]
