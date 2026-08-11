"""Event bus protocol + in-memory backend tests."""

from __future__ import annotations

import pytest

from src.foundry.bus import get_event_bus, reset_event_bus
from src.foundry.bus.memory import MemoryEventBus
from src.foundry.bus.redis_streams import RedisStreamsEventBus


@pytest.fixture(autouse=True)
def _reset_bus():
    reset_event_bus()
    yield
    reset_event_bus()


@pytest.mark.asyncio
async def test_memory_publish_subscribe_ack():
    bus = MemoryEventBus()
    mid = await bus.publish("jobs", {"job_id": "j1"}, headers={"k": "v"})
    assert mid
    msg = await bus.subscribe("jobs", timeout_sec=0.5)
    assert msg is not None
    assert msg.payload["job_id"] == "j1"
    assert msg.headers.get("k") == "v"
    await bus.ack(msg)
    assert await bus.subscribe("jobs", timeout_sec=0.1) is None


@pytest.mark.asyncio
async def test_memory_nack_requeues():
    bus = MemoryEventBus()
    await bus.publish("t", {"n": 1})
    msg = await bus.subscribe("t", timeout_sec=0.5)
    assert msg is not None
    await bus.nack(msg, requeue=True)
    again = await bus.subscribe("t", timeout_sec=0.5)
    assert again is not None
    assert again.payload["n"] == 1
    await bus.ack(again)


@pytest.mark.asyncio
async def test_memory_subscribe_timeout():
    bus = MemoryEventBus()
    assert await bus.subscribe("empty", timeout_sec=0.05) is None


@pytest.mark.asyncio
async def test_get_event_bus_default_memory():
    bus = get_event_bus("memory")
    assert isinstance(bus, MemoryEventBus)
    await bus.publish("x", {"a": 1})
    msg = await bus.subscribe("x", timeout_sec=0.5)
    assert msg is not None


@pytest.mark.asyncio
async def test_redis_stub_without_url_raises():
    bus = RedisStreamsEventBus(redis_url="")
    with pytest.raises(NotImplementedError):
        await bus.publish("t", {})
