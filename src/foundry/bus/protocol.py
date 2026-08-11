"""
EventBus protocol: publish / subscribe / ack / nack.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional, Protocol, runtime_checkable


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class BusMessage:
    """Envelope delivered on the bus."""

    message_id: str
    topic: str
    payload: dict[str, Any] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    delivered_at: datetime = field(default_factory=_utcnow)
    # Consumer-group delivery handle (backend-specific; e.g. redis stream id)
    delivery_tag: str = ""


@runtime_checkable
class EventBus(Protocol):
    """Swappable event bus interface."""

    async def publish(
        self,
        topic: str,
        payload: dict[str, Any],
        *,
        headers: Optional[dict[str, str]] = None,
        message_id: Optional[str] = None,
    ) -> str:
        """Publish a message; return message_id."""
        ...

    async def subscribe(
        self,
        topic: str,
        *,
        group: str = "default",
        consumer: str = "worker-1",
        timeout_sec: float = 1.0,
    ) -> Optional[BusMessage]:
        """Block up to timeout for the next message (or return None)."""
        ...

    async def ack(self, message: BusMessage) -> None:
        """Acknowledge successful processing."""
        ...

    async def nack(self, message: BusMessage, *, requeue: bool = True) -> None:
        """Negative-ack; optionally requeue for retry."""
        ...

    async def close(self) -> None:
        """Release backend resources."""
        ...
