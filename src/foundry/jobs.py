"""
Durable job service: create / get / complete / fail with content-hash idempotency.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.foundry.db import get_session_factory
from src.foundry.idempotency import content_hash
from src.foundry.metrics_export import get_foundry_metrics
from src.foundry.models import RunRow
from src.foundry.schemas import JobRecord, JobStatus
from src.shared.logger import get_logger

logger = get_logger("foundry.jobs")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _row_to_record(row: RunRow) -> JobRecord:
    try:
        result_summary = json.loads(row.result_json or "{}")
    except json.JSONDecodeError:
        result_summary = {}
    try:
        failure_modes = json.loads(row.failure_modes_json or "[]")
    except json.JSONDecodeError:
        failure_modes = []
    status: JobStatus
    try:
        status = JobStatus(row.status)
    except ValueError:
        status = JobStatus.PENDING
    return JobRecord(
        job_id=row.job_id,
        trace_id=row.trace_id or "",
        task=row.task or "",
        status=status,
        input_hash=row.input_hash or "",
        pipeline_version=row.pipeline_version or "default",
        result_summary=result_summary if isinstance(result_summary, dict) else {},
        pack_id=row.pack_id,
        failure_type=row.failure_type,
        failure_modes=failure_modes if isinstance(failure_modes, list) else [],
        cost_usd=float(row.cost_usd or 0.0),
        latency_ms=float(row.latency_ms or 0.0),
        created_at=row.created_at,
        updated_at=row.updated_at,
        completed_at=row.completed_at,
    )


async def create_job(
    task: str,
    input_payload: dict[str, Any],
    *,
    pipeline_version: str = "default",
    trace_id: str = "",
    status: JobStatus | str = JobStatus.PENDING,
    result_summary: Optional[dict[str, Any]] = None,
    cost_usd: float = 0.0,
    latency_ms: float = 0.0,
    failure_type: Optional[str] = None,
    failure_modes: Optional[list[str]] = None,
    pack_id: Optional[str] = None,
) -> tuple[JobRecord, bool]:
    """Create a job or return the existing one for the same input_hash + pipeline.

    Returns ``(record, created)`` where ``created`` is False on idempotent hit.
    """
    input_hash = content_hash({"task": task, "input": input_payload, "pipeline_version": pipeline_version})
    if isinstance(status, str):
        try:
            status = JobStatus(status)
        except ValueError:
            status = JobStatus.PENDING

    from src.foundry.db import ensure_db_ready

    await ensure_db_ready()
    factory = get_session_factory()
    metrics = get_foundry_metrics()

    # Idempotent lookup first
    async with factory() as session:
        existing = await session.scalar(
            select(RunRow).where(
                RunRow.input_hash == input_hash,
                RunRow.pipeline_version == pipeline_version,
            )
        )
        if existing is not None:
            metrics.inc_jobs_created(idempotent=True)
            logger.info(
                "job_idempotent_hit",
                job_id=existing.job_id,
                input_hash=input_hash[:16],
                pipeline_version=pipeline_version,
            )
            return _row_to_record(existing), False

    job_id = str(uuid.uuid4())
    now = _utcnow()
    terminal = status in (
        JobStatus.SUCCESS,
        JobStatus.PARTIAL,
        JobStatus.FAILED,
        JobStatus.CANCELLED,
    )
    row = RunRow(
        job_id=job_id,
        trace_id=trace_id or job_id,
        task=task,
        status=status.value if isinstance(status, JobStatus) else str(status),
        input_hash=input_hash,
        pipeline_version=pipeline_version,
        result_json=json.dumps(result_summary or {}, default=str),
        pack_id=pack_id,
        failure_type=failure_type,
        failure_modes_json=json.dumps(failure_modes or []),
        cost_usd=cost_usd,
        latency_ms=latency_ms,
        created_at=now,
        updated_at=now,
        completed_at=now if terminal else None,
    )

    async with factory() as session:
        session.add(row)
        try:
            await session.commit()
            await session.refresh(row)
        except IntegrityError:
            # Race: another writer inserted the same (input_hash, pipeline_version)
            await session.rollback()
            existing = await session.scalar(
                select(RunRow).where(
                    RunRow.input_hash == input_hash,
                    RunRow.pipeline_version == pipeline_version,
                )
            )
            if existing is None:
                raise
            metrics.inc_jobs_created(idempotent=True)
            return _row_to_record(existing), False

    metrics.inc_jobs_created(idempotent=False)
    if terminal and status != JobStatus.FAILED:
        metrics.inc_jobs_completed(cost_usd)
    elif status == JobStatus.FAILED:
        metrics.inc_jobs_failed()

    logger.info(
        "job_created",
        job_id=job_id,
        task=task,
        status=row.status,
        input_hash=input_hash[:16],
        pipeline_version=pipeline_version,
    )
    return _row_to_record(row), True


async def get_job(job_id: str) -> Optional[JobRecord]:
    """Fetch a job by ID."""
    from src.foundry.db import ensure_db_ready

    await ensure_db_ready()
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(RunRow, job_id)
        if row is None:
            return None
        return _row_to_record(row)


async def get_job_by_trace(trace_id: str) -> Optional[JobRecord]:
    """Fetch the most recent job for a trace_id."""
    from src.foundry.db import ensure_db_ready

    await ensure_db_ready()
    factory = get_session_factory()
    async with factory() as session:
        result = await session.scalars(
            select(RunRow)
            .where(RunRow.trace_id == trace_id)
            .order_by(RunRow.created_at.desc())
            .limit(1)
        )
        row = result.first()
        if row is None:
            return None
        return _row_to_record(row)


async def complete_job(
    job_id: str,
    *,
    status: JobStatus | str = JobStatus.SUCCESS,
    result_summary: Optional[dict[str, Any]] = None,
    pack_id: Optional[str] = None,
    cost_usd: float = 0.0,
    latency_ms: float = 0.0,
    failure_modes: Optional[list[str]] = None,
) -> Optional[JobRecord]:
    """Mark a job as complete (success / partial)."""
    from src.foundry.db import ensure_db_ready

    await ensure_db_ready()
    if isinstance(status, str):
        status = JobStatus(status)
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(RunRow, job_id)
        if row is None:
            return None
        now = _utcnow()
        row.status = status.value
        if result_summary is not None:
            row.result_json = json.dumps(result_summary, default=str)
        if pack_id is not None:
            row.pack_id = pack_id
        row.cost_usd = cost_usd
        row.latency_ms = latency_ms
        if failure_modes is not None:
            row.failure_modes_json = json.dumps(failure_modes)
        row.updated_at = now
        row.completed_at = now
        await session.commit()
        await session.refresh(row)
        record = _row_to_record(row)

    get_foundry_metrics().inc_jobs_completed(cost_usd)
    logger.info("job_completed", job_id=job_id, status=status.value, cost_usd=cost_usd)
    return record


async def fail_job(
    job_id: str,
    *,
    failure_type: str = "error",
    failure_modes: Optional[list[str]] = None,
    result_summary: Optional[dict[str, Any]] = None,
    cost_usd: float = 0.0,
    latency_ms: float = 0.0,
) -> Optional[JobRecord]:
    """Mark a job as failed."""
    from src.foundry.db import ensure_db_ready

    await ensure_db_ready()
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(RunRow, job_id)
        if row is None:
            return None
        now = _utcnow()
        row.status = JobStatus.FAILED.value
        row.failure_type = failure_type
        row.failure_modes_json = json.dumps(failure_modes or [])
        if result_summary is not None:
            row.result_json = json.dumps(result_summary, default=str)
        row.cost_usd = cost_usd
        row.latency_ms = latency_ms
        row.updated_at = now
        row.completed_at = now
        await session.commit()
        await session.refresh(row)
        record = _row_to_record(row)

    get_foundry_metrics().inc_jobs_failed()
    logger.info("job_failed", job_id=job_id, failure_type=failure_type)
    return record


async def set_job_pack_id(job_id: str, pack_id: str) -> None:
    """Attach a pack_id to an existing job."""
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(RunRow, job_id)
        if row is None:
            return
        row.pack_id = pack_id
        row.updated_at = _utcnow()
        await session.commit()
