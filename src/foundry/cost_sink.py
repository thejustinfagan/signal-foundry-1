"""
Best-effort dual-write of CostTracker records into cost_records table.

Never raises into the hot LLM path — failures are logged only.
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from src.shared.logger import get_logger

logger = get_logger("foundry.cost_sink")

_pending: list[dict[str, Any]] = []
_MAX_PENDING = 500


def enqueue_cost_record(
    *,
    trace_id: str = "",
    task: str = "",
    operation: str = "",
    model: str = "",
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost_usd: float = 0.0,
    latency_ms: float = 0.0,
) -> None:
    """Buffer a cost row for later async flush (thread-safe enough for CPython list append)."""
    if len(_pending) >= _MAX_PENDING:
        # Drop oldest to bound memory
        del _pending[: len(_pending) - _MAX_PENDING + 1]
    _pending.append(
        {
            "trace_id": trace_id or "",
            "task": task or "",
            "operation": operation or "",
            "model": model or "",
            "tokens_in": int(tokens_in or 0),
            "tokens_out": int(tokens_out or 0),
            "cost_usd": float(cost_usd or 0.0),
            "latency_ms": float(latency_ms or 0.0),
        }
    )
    # Try schedule flush if loop running
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(flush_pending_cost_records())
    except RuntimeError:
        pass


async def flush_pending_cost_records() -> int:
    """Write buffered cost rows to DB. Returns number written."""
    if not _pending:
        return 0
    batch = list(_pending)
    _pending.clear()
    try:
        from src.foundry.db import ensure_db_ready, get_session_factory
        from src.foundry.models import CostRecordRow

        await ensure_db_ready()
        factory = get_session_factory()
        async with factory() as session:
            for item in batch:
                session.add(
                    CostRecordRow(
                        trace_id=item["trace_id"],
                        task=item["task"],
                        operation=item["operation"],
                        model=item["model"],
                        tokens_in=item["tokens_in"],
                        tokens_out=item["tokens_out"],
                        cost_usd=item["cost_usd"],
                        latency_ms=item["latency_ms"],
                    )
                )
            await session.commit()
        return len(batch)
    except Exception as e:
        # Re-queue on failure (best-effort)
        _pending[:0] = batch
        logger.warning("cost_sink_flush_failed", error=str(e)[:160], n=len(batch))
        return 0


def pending_count() -> int:
    return len(_pending)
