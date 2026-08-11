"""
In-process asyncio EventBus for single-node Foundry deployments.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import defaultdict, deque
from typing import Any, Optional

from src.foundry.bus.protocol import BusMessage
from src.shared.logger import get_logger

logger = get_logger("foundry.bus.memory")


class MemoryEventBus:
    """asyncio.Queue-backed bus with per-topic FIFO and simple ack/nack.

    Suitable for single-process API+worker demos and offline tests.
    Not durable across process restarts — use Redis Streams (Phase 4) for HA.
    """

    def __init__(self, maxsize: int = 0) -> None:
        self._queues: dict[str, asyncio.Queue[BusMessage]] = defaultdict(
            lambda: asyncio.Queue(maxsize=maxsize)
        )
        self._inflight: dict[str, BusMessage] = {}
        self._nacked: dict[str, deque[BusMessage]] = defaultdict(deque)
        self._closed = False
        self._lock = asyncio.Lock()

    async def publish(
        self,
        topic: str,
        payload: dict[str, Any],
        *,
        headers: Optional[dict[str, str]] = None,
        message_id: Optional[str] = None,
    ) -> str:
        if self._closed:
            raise RuntimeError("MemoryEventBus is closed")
        mid = message_id or str(uuid.uuid4())
        msg = BusMessage(
            message_id=mid,
            topic=topic,
            payload=dict(payload),
            headers=dict(headers or {}),
            delivery_tag=mid,
        )
        await self._queues[topic].put(msg)
        logger.debug("bus_publish", topic=topic, message_id=mid)
        return mid

    async def subscribe(
        self,
        topic: str,
        *,
        group: str = "default",
        consumer: str = "worker-1",
        timeout_sec: float = 1.0,
    ) -> Optional[BusMessage]:
        """Pop next message: nacked first, then queue. group/consumer are no-ops."""
        _ = group, consumer  # protocol parity with redis streams
        if self._closed:
            return None

        if self._nacked[topic]:
            msg = self._nacked[topic].popleft()
            self._inflight[msg.message_id] = msg
            return msg

        try:
            msg = await asyncio.wait_for(self._queues[topic].get(), timeout=timeout_sec)
        except asyncio.TimeoutError:
            return None
        self._inflight[msg.message_id] = msg
        return msg

    async def ack(self, message: BusMessage) -> None:
        self._inflight.pop(message.message_id, None)
        logger.debug("bus_ack", topic=message.topic, message_id=message.message_id)

    async def nack(self, message: BusMessage, *, requeue: bool = True) -> None:
        self._inflight.pop(message.message_id, None)
        if requeue:
            self._nacked[message.topic].append(message)
        logger.debug(
            "bus_nack",
            topic=message.topic,
            message_id=message.message_id,
            requeue=requeue,
        )

    async def close(self) -> None:
        self._closed = True
        self._inflight.clear()
        self._nacked.clear()

    def pending_count(self, topic: str) -> int:
        """Approximate queued + nacked messages (tests / metrics)."""
        q = self._queues.get(topic)
        n_q = q.qsize() if q is not None else 0
        return n_q + len(self._nacked.get(topic, ()))
