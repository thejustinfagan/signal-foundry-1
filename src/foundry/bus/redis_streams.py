"""
Redis Streams EventBus — thin optional adapter (stub by default).

Enabled only when FOUNDRY_BUS=redis and redis is importable. Without a live
Redis connection the adapter fails closed on publish/subscribe with a clear
error so single-node deployments stay on MemoryEventBus.
"""

from __future__ import annotations

import uuid
from typing import Any, Optional

from src.foundry.bus.protocol import BusMessage
from src.shared.logger import get_logger

logger = get_logger("foundry.bus.redis")


class RedisStreamsEventBus:
    """Optional Redis Streams backend.

    Phase 2 ships a **stub**: methods raise ``NotImplementedError`` unless
    ``FOUNDRY_REDIS_URL`` is set *and* the ``redis`` package is installed.
    Production multi-worker bus lands in Phase 4.
    """

    def __init__(self, redis_url: Optional[str] = None) -> None:
        if redis_url is None:
            try:
                from src.config import get_settings

                redis_url = getattr(get_settings(), "foundry_redis_url", "") or ""
            except Exception:
                redis_url = ""
        self.redis_url = redis_url
        self._client: Any = None
        self._closed = False

    def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self.redis_url:
            raise NotImplementedError(
                "RedisStreamsEventBus requires FOUNDRY_REDIS_URL. "
                "Use FOUNDRY_BUS=memory (default) for single-node."
            )
        try:
            import redis.asyncio as redis_async  # type: ignore[import-untyped]
        except ImportError as e:
            raise NotImplementedError(
                "redis package not installed. pip install redis, or use FOUNDRY_BUS=memory."
            ) from e
        self._client = redis_async.from_url(self.redis_url, decode_responses=True)
        logger.info("redis_streams_client_created")
        return self._client

    async def publish(
        self,
        topic: str,
        payload: dict[str, Any],
        *,
        headers: Optional[dict[str, str]] = None,
        message_id: Optional[str] = None,
    ) -> str:
        """XADD to stream ``foundry:{topic}``. Stub raises without redis."""
        mid = message_id or str(uuid.uuid4())
        client = self._ensure_client()
        import json

        fields = {
            "message_id": mid,
            "payload": json.dumps(payload, default=str),
            "headers": json.dumps(headers or {}, default=str),
        }
        stream_id = await client.xadd(f"foundry:{topic}", fields)
        logger.debug("redis_publish", topic=topic, message_id=mid, stream_id=stream_id)
        return mid

    async def subscribe(
        self,
        topic: str,
        *,
        group: str = "default",
        consumer: str = "worker-1",
        timeout_sec: float = 1.0,
    ) -> Optional[BusMessage]:
        """XREADGROUP from stream. Stub raises without redis."""
        client = self._ensure_client()
        import json

        stream = f"foundry:{topic}"
        try:
            await client.xgroup_create(stream, group, id="0", mkstream=True)
        except Exception:
            # Group already exists
            pass

        block_ms = max(1, int(timeout_sec * 1000))
        rows = await client.xreadgroup(
            groupname=group,
            consumername=consumer,
            streams={stream: ">"},
            count=1,
            block=block_ms,
        )
        if not rows:
            return None
        _stream_name, messages = rows[0]
        if not messages:
            return None
        stream_id, fields = messages[0]
        payload = json.loads(fields.get("payload") or "{}")
        headers = json.loads(fields.get("headers") or "{}")
        mid = fields.get("message_id") or stream_id
        return BusMessage(
            message_id=mid,
            topic=topic,
            payload=payload if isinstance(payload, dict) else {},
            headers=headers if isinstance(headers, dict) else {},
            delivery_tag=stream_id,
        )

    async def ack(self, message: BusMessage) -> None:
        client = self._ensure_client()
        stream = f"foundry:{message.topic}"
        if message.delivery_tag:
            await client.xack(stream, "default", message.delivery_tag)

    async def nack(self, message: BusMessage, *, requeue: bool = True) -> None:
        """Redis: leave pending for claim; requeue not fully implemented in stub."""
        _ = requeue
        logger.warning(
            "redis_nack_stub",
            message_id=message.message_id,
            note="pending entry left for XAUTOCLAIM (Phase 4)",
        )

    async def close(self) -> None:
        self._closed = True
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None
