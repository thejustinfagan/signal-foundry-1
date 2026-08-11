"""
Foundry HTTP routes under ``/api/v1/foundry/``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from src.foundry.jobs import create_job, get_job, get_job_by_trace
from src.foundry.metrics_export import get_foundry_metrics
from src.foundry.packs import get_pack
from src.foundry.schemas import (
    CreateJobRequest,
    CreateJobResponse,
    JobRecord,
    PackResponse,
)
from src.shared.logger import get_logger

logger = get_logger("foundry.router")

router = APIRouter()


@router.post("/jobs", response_model=CreateJobResponse, tags=["Foundry"])
async def create_foundry_job(body: CreateJobRequest, request: Request) -> CreateJobResponse:
    """Create a durable job (content-hash idempotent on input + pipeline_version).

    Does **not** execute task engines. Sync task APIs remain the default
    execution path; this endpoint records work for status polling / dual-write.
    """
    from src.config import get_settings

    settings = get_settings()
    if not settings.foundry_enable_jobs:
        raise HTTPException(
            status_code=503,
            detail="Foundry jobs disabled. Set FOUNDRY_JOBS=1 / foundry_enable_jobs=true.",
        )

    trace_id = body.trace_id or getattr(request.state, "trace_id", "") or ""
    record, created = await create_job(
        task=body.task,
        input_payload=body.input,
        pipeline_version=body.pipeline_version,
        trace_id=trace_id,
        status=body.status or "pending",
        result_summary=body.result_summary,
        cost_usd=body.cost_usd,
        latency_ms=body.latency_ms,
        failure_type=body.failure_type,
        failure_modes=body.failure_modes,
    )
    return CreateJobResponse(
        job=record,
        created=created,
        message="created" if created else "idempotent_hit",
    )


@router.get("/jobs/by-trace/{trace_id}", response_model=JobRecord, tags=["Foundry"])
async def get_foundry_job_by_trace(trace_id: str) -> JobRecord:
    """Lookup the most recent job for a trace_id."""
    from src.config import get_settings

    if not get_settings().foundry_enable_jobs:
        raise HTTPException(status_code=503, detail="Foundry jobs disabled.")

    record = await get_job_by_trace(trace_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"No job for trace_id: {trace_id}")
    return record


@router.get("/jobs/{job_id}", response_model=JobRecord, tags=["Foundry"])
async def get_foundry_job(job_id: str) -> JobRecord:
    """Fetch job status + result summary by job_id."""
    from src.config import get_settings

    if not get_settings().foundry_enable_jobs:
        raise HTTPException(status_code=503, detail="Foundry jobs disabled.")

    record = await get_job(job_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
    return record


@router.get("/packs/{pack_id}", response_model=PackResponse, tags=["Foundry"])
async def get_foundry_pack(pack_id: str) -> PackResponse:
    """Fetch evidence pack metadata and on-disk path."""
    found = await get_pack(pack_id)
    if found is None:
        raise HTTPException(status_code=404, detail=f"Pack not found: {pack_id}")
    meta, path = found
    return PackResponse(pack=meta, path=path)


@router.get("/metrics", tags=["Foundry"])
async def foundry_metrics() -> dict[str, Any]:
    """In-memory foundry counters (jobs/packs/budget stops)."""
    return get_foundry_metrics().snapshot()
