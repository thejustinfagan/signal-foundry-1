"""
Redis Streams EventBus — production-capable thin adapter.

Enabled when FOUNDRY_BUS=redis and FOUNDRY_REDIS_URL is set. Without redis
package or URL, raises NotImplementedError so callers stay on MemoryEventBus.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Optional

from src.foundry.bus.protocol import BusMessage
from src.shared.logger import get_logger

logger = get_logger("foundry.bus.redis")


class RedisStreamsEventBus:
    """Redis Streams backend with consumer groups + XACK + XAUTOCLAIM support."""

    def __init__(
        self,
        redis_url: Optional[str] = None,
        *,
        default_group: str = "default",
        claim_idle_ms: int = 60_000,
    ) -> None:
        if redis_url is None:
            try:
                from src.config import get_settings

                redis_url = getattr(get_settings(), "foundry_redis_url", "") or ""
            except Exception:
                redis_url = ""
        self.redis_url = redis_url
        self.default_group = default_group
        self.claim_idle_ms = claim_idle_ms
        self._client: Any = None
        self._closed = False
        self._groups_ready: set[str] = set()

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

    def _stream(self, topic: str) -> str:
        return f"foundry:{topic}"

    async def _ensure_group(self, stream: str, group: str) -> None:
        key = f"{stream}:{group}"
        if key in self._groups_ready:
            return
        client = self._ensure_client()
        try:
            await client.xgroup_create(stream, group, id="0", mkstream=True)
        except Exception as e:
            # BUSYGROUP = already exists
            if "BUSYGROUP" not in str(e).upper() and "already exists" not in str(e).lower():
                logger.debug("xgroup_create_note", error=str(e)[:120])
        self._groups_ready.add(key)

    async def publish(
        self,
        topic: str,
        payload: dict[str, Any],
        *,
        headers: Optional[dict[str, str]] = None,
        message_id: Optional[str] = None,
    ) -> str:
        """XADD to stream ``foundry:{topic}``."""
        mid = message_id or str(uuid.uuid4())
        client = self._ensure_client()
        fields = {
            "message_id": mid,
            "payload": json.dumps(payload, default=str),
            "headers": json.dumps(headers or {}, default=str),
        }
        stream_id = await client.xadd(self._stream(topic), fields)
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
        """XREADGROUP; on idle, attempt XAUTOCLAIM of stale pending messages."""
        client = self._ensure_client()
        stream = self._stream(topic)
        await self._ensure_group(stream, group)

        block_ms = max(1, int(timeout_sec * 1000))
        rows = await client.xreadgroup(
            groupname=group,
            consumername=consumer,
            streams={stream: ">"},
            count=1,
            block=block_ms,
        )
        if not rows:
            # Try reclaim idle pending messages for multi-worker crash recovery
            try:
                claimed = await client.xautoclaim(
                    stream,
                    group,
                    consumer,
                    min_idle_time=self.claim_idle_ms,
                    start_id="0-0",
                    count=1,
                )
                # redis-py: (next_id, [(id, fields), ...], deleted_ids?)
                messages = None
                if isinstance(claimed, (list, tuple)) and len(claimed) >= 2:
                    messages = claimed[1]
                if messages:
                    stream_id, fields = messages[0]
                    return self._to_message(topic, stream_id, fields, group=group)
            except Exception as e:
                logger.debug("xautoclaim_skip", error=str(e)[:100])
            return None

        _stream_name, messages = rows[0]
        if not messages:
            return None
        stream_id, fields = messages[0]
        return self._to_message(topic, stream_id, fields, group=group)

    def _to_message(
        self,
        topic: str,
        stream_id: str,
        fields: dict[str, Any],
        *,
        group: str,
    ) -> BusMessage:
        payload = json.loads(fields.get("payload") or "{}")
        headers = json.loads(fields.get("headers") or "{}")
        if not isinstance(headers, dict):
            headers = {}
        headers["_redis_group"] = group
        mid = fields.get("message_id") or stream_id
        return BusMessage(
            message_id=mid,
            topic=topic,
            payload=payload if isinstance(payload, dict) else {},
            headers=headers,
            delivery_tag=stream_id,
        )

    async def ack(self, message: BusMessage) -> None:
        client = self._ensure_client()
        stream = self._stream(message.topic)
        group = (message.headers or {}).get("_redis_group") or self.default_group
        if message.delivery_tag:
            await client.xack(stream, group, message.delivery_tag)

    async def nack(self, message: BusMessage, *, requeue: bool = True) -> None:
        """Leave message pending for XAUTOCLAIM by another consumer.

        With requeue=False, ACK and drop (poison pill).
        """
        if not requeue:
            await self.ack(message)
            logger.warning("redis_nack_dropped", message_id=message.message_id)
            return
        logger.warning(
            "redis_nack_pending",
            message_id=message.message_id,
            note="left for XAUTOCLAIM",
        )

    async def close(self) -> None:
        self._closed = True
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None
        self._groups_ready.clear()
