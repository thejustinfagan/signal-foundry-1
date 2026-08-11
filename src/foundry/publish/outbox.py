"""
Transactional outbox for webhook / filesystem publish with retry.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import select

from src.foundry.db import get_session_factory
from src.foundry.models import OutboxRow
from src.foundry.publish.filesystem import publish_to_filesystem
from src.foundry.publish.webhook import backoff_seconds, deliver_webhook
from src.shared.logger import get_logger

logger = get_logger("foundry.outbox")

OUTBOX_PENDING = "pending"
OUTBOX_DELIVERED = "delivered"
OUTBOX_FAILED = "failed"
OUTBOX_DEAD = "dead"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class OutboxRecord:
    """API-facing outbox row."""

    outbox_id: str
    job_id: str
    channel: str
    status: str
    content_hash: str
    attempts: int
    max_attempts: int
    last_error: str
    target: str
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    delivered_at: Optional[datetime] = None
    next_attempt_at: Optional[datetime] = None


def _row_to_record(row: OutboxRow) -> OutboxRecord:
    return OutboxRecord(
        outbox_id=row.outbox_id,
        job_id=row.job_id or "",
        channel=row.channel or "",
        status=row.status or OUTBOX_PENDING,
        content_hash=row.content_hash or "",
        attempts=int(row.attempts or 0),
        max_attempts=int(row.max_attempts or 3),
        last_error=row.last_error or "",
        target=row.target or "",
        created_at=row.created_at,
        updated_at=row.updated_at,
        delivered_at=row.delivered_at,
        next_attempt_at=row.next_attempt_at,
    )


async def enqueue_outbox(
    *,
    job_id: str,
    channel: str,
    payload: dict[str, Any],
    content_hash: str = "",
    target: str = "",
    max_attempts: int = 3,
    outbox_id: Optional[str] = None,
) -> OutboxRecord:
    """Insert a pending outbox row."""
    from src.foundry.db import ensure_db_ready

    await ensure_db_ready()
    oid = outbox_id or str(uuid.uuid4())
    now = _utcnow()
    row = OutboxRow(
        outbox_id=oid,
        job_id=job_id,
        channel=channel,
        status=OUTBOX_PENDING,
        content_hash=content_hash,
        payload_json=json.dumps(payload, default=str),
        target=target,
        attempts=0,
        max_attempts=max_attempts,
        last_error="",
        next_attempt_at=now,
        created_at=now,
        updated_at=now,
    )
    factory = get_session_factory()
    async with factory() as session:
        session.add(row)
        await session.commit()
        await session.refresh(row)
        rec = _row_to_record(row)
    logger.info("outbox_enqueued", outbox_id=oid, job_id=job_id, channel=channel)
    return rec


async def get_outbox(outbox_id: str) -> Optional[OutboxRecord]:
    from src.foundry.db import ensure_db_ready

    await ensure_db_ready()
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(OutboxRow, outbox_id)
        if row is None:
            return None
        return _row_to_record(row)


async def list_outbox(
    *,
    status: Optional[str] = None,
    job_id: Optional[str] = None,
    limit: int = 50,
) -> list[OutboxRecord]:
    from src.foundry.db import ensure_db_ready

    await ensure_db_ready()
    factory = get_session_factory()
    async with factory() as session:
        q = select(OutboxRow).order_by(OutboxRow.created_at.desc()).limit(limit)
        if status:
            q = q.where(OutboxRow.status == status)
        if job_id:
            q = q.where(OutboxRow.job_id == job_id)
        rows = (await session.scalars(q)).all()
        return [_row_to_record(r) for r in rows]


async def is_content_hash_published(content_hash: str) -> bool:
    """True if any delivered outbox row shares this content_hash."""
    if not content_hash:
        return False
    from src.foundry.db import ensure_db_ready

    await ensure_db_ready()
    factory = get_session_factory()
    async with factory() as session:
        row = await session.scalar(
            select(OutboxRow)
            .where(
                OutboxRow.content_hash == content_hash,
                OutboxRow.status == OUTBOX_DELIVERED,
            )
            .limit(1)
        )
        return row is not None


async def process_outbox_once(
    *,
    outbox_id: Optional[str] = None,
    webhook_url: str = "",
    webhook_secret: str = "",
    publish_dir: str = "",
    deliver_fn: Any = None,
    fs_fn: Any = None,
) -> Optional[OutboxRecord]:
    """Claim one due outbox row and attempt delivery.

    ``deliver_fn`` / ``fs_fn`` are injectable for unit tests.
    """
    from src.foundry.db import ensure_db_ready

    await ensure_db_ready()
    factory = get_session_factory()
    now = _utcnow()

    async with factory() as session:
        if outbox_id:
            row = await session.get(OutboxRow, outbox_id)
        else:
            row = await session.scalar(
                select(OutboxRow)
                .where(
                    OutboxRow.status == OUTBOX_PENDING,
                    OutboxRow.next_attempt_at <= now,
                )
                .order_by(OutboxRow.next_attempt_at.asc())
                .limit(1)
            )
        if row is None:
            return None
        if row.status not in (OUTBOX_PENDING, OUTBOX_FAILED):
            return _row_to_record(row)

        try:
            payload = json.loads(row.payload_json or "{}")
        except json.JSONDecodeError:
            payload = {}

        channel = (row.channel or "filesystem").lower()
        target = row.target or ""
        ok = False
        err = ""
        path = ""

        if channel in ("webhook", "http"):
            url = target or webhook_url
            fn = deliver_fn or deliver_webhook
            ok, err, _code = fn(url, payload, secret=webhook_secret)
        elif channel in ("filesystem", "fs", "file"):
            directory = target or publish_dir
            fn = fs_fn or publish_to_filesystem
            ok, path, err = fn(
                payload,
                directory=directory,
                job_id=row.job_id,
                content_hash=row.content_hash,
            )
        else:
            ok, err = False, f"unknown_channel:{channel}"

        row.attempts = int(row.attempts or 0) + 1
        row.updated_at = now
        if ok:
            row.status = OUTBOX_DELIVERED
            row.delivered_at = now
            row.last_error = ""
            if path:
                # stash path in last_error field? better: leave clean; log only
                pass
            logger.info("outbox_delivered", outbox_id=row.outbox_id, channel=channel, path=path)
        else:
            row.last_error = (err or "delivery_failed")[:500]
            max_a = int(row.max_attempts or 3)
            if row.attempts >= max_a:
                row.status = OUTBOX_DEAD
                logger.warning(
                    "outbox_dead",
                    outbox_id=row.outbox_id,
                    attempts=row.attempts,
                    error=row.last_error[:120],
                )
            else:
                row.status = OUTBOX_PENDING
                delay = backoff_seconds(row.attempts)
                row.next_attempt_at = now + timedelta(seconds=delay)
                logger.warning(
                    "outbox_retry_scheduled",
                    outbox_id=row.outbox_id,
                    attempts=row.attempts,
                    next_in_sec=delay,
                    error=row.last_error[:120],
                )

        await session.commit()
        await session.refresh(row)
        return _row_to_record(row)
