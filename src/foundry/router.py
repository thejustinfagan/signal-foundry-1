"""
Foundry HTTP routes under ``/api/v1/foundry/``.

Phase 1: jobs, packs, metrics.
Phase 2: GitHub webhook intake, outbox status, list jobs.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from src.foundry.jobs import create_job, get_job, get_job_by_trace, list_jobs, retry_job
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

    Does **not** execute task engines in-process. When a worker is running it
    will claim pending jobs. Without a worker, the job stays ``pending`` and
    sync task APIs remain the default execution path (degraded mode).
    """
    from src.config import get_settings
    from src.foundry.bus import get_event_bus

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

    # Best-effort bus notify for in-process workers (never required for API)
    if created and record.status.value == "pending":
        try:
            bus = get_event_bus()
            await bus.publish(
                settings.foundry_topic,
                {
                    "job_id": record.job_id,
                    "task": record.task,
                    "trace_id": record.trace_id,
                },
                headers={"source": "api"},
            )
        except Exception as e:
            logger.warning("bus_publish_on_create_failed", error=str(e)[:120])

    return CreateJobResponse(
        job=record,
        created=created,
        message="created" if created else "idempotent_hit",
    )


@router.get("/jobs", tags=["Foundry"])
async def list_foundry_jobs(
    status: Optional[str] = None,
    task: Optional[str] = None,
    limit: int = 50,
) -> list[JobRecord]:
    """List recent jobs (admin / CLI companion)."""
    from src.config import get_settings

    if not get_settings().foundry_enable_jobs:
        raise HTTPException(status_code=503, detail="Foundry jobs disabled.")
    return await list_jobs(status=status, task=task, limit=limit)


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


@router.post("/jobs/{job_id}/retry", response_model=JobRecord, tags=["Foundry"])
async def retry_foundry_job(job_id: str) -> JobRecord:
    """Re-queue a job as pending for the worker."""
    from src.config import get_settings

    if not get_settings().foundry_enable_jobs:
        raise HTTPException(status_code=503, detail="Foundry jobs disabled.")
    record = await retry_job(job_id)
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


@router.get("/outbox", tags=["Foundry"])
async def foundry_outbox_list(
    status: Optional[str] = None,
    job_id: Optional[str] = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List outbox publish rows."""
    from src.foundry.publish.outbox import list_outbox

    rows = await list_outbox(status=status, job_id=job_id, limit=limit)
    return [
        {
            "outbox_id": r.outbox_id,
            "job_id": r.job_id,
            "channel": r.channel,
            "status": r.status,
            "content_hash": r.content_hash,
            "attempts": r.attempts,
            "max_attempts": r.max_attempts,
            "last_error": r.last_error,
            "target": r.target,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "delivered_at": r.delivered_at.isoformat() if r.delivered_at else None,
        }
        for r in rows
    ]


# --- Phase 3: improvement controller (admin) ---


@router.get("/improve/status", tags=["Foundry"])
async def improve_status_api() -> dict[str, Any]:
    """Improvement controller status (inbox, registry, guards)."""
    from src.foundry.improve.scheduler import improve_status

    return await improve_status()


@router.get("/improve/promotions", tags=["Foundry"])
async def list_promotions_api(limit: int = 50) -> list[dict[str, Any]]:
    """List prompt promotion audit events."""
    from src.foundry.improve.promotion import list_promotions

    return await list_promotions(limit=limit)


@router.post("/improve/promotions/propose", tags=["Foundry"])
async def propose_promotion_api(body: dict[str, Any]) -> dict[str, Any]:
    """Evaluate promotion floors without activating (HITL still required)."""
    from src.foundry.improve.promotion import propose_promotion

    try:
        return await propose_promotion(
            task=str(body.get("task") or ""),
            stem=str(body.get("stem") or ""),
            from_version=str(body.get("from_version") or ""),
            to_version=str(body.get("to_version") or ""),
            active_report_path=str(body.get("active_report_path") or ""),
            candidate_report_path=str(body.get("candidate_report_path") or ""),
            epsilon=float(body.get("epsilon", 0.02)),
            cost_slack=float(body.get("cost_slack", 0.15)),
        )
    except (OSError, ValueError, json.JSONDecodeError) as e:
        raise HTTPException(status_code=400, detail=str(e)[:300]) from e


@router.post("/improve/promotions/confirm", tags=["Foundry"])
async def confirm_promotion_api(body: dict[str, Any]) -> dict[str, Any]:
    """Confirm HITL promotion. Requires confirm=true and confirmed_by."""
    from src.foundry.improve.promotion import confirm_promotion

    try:
        result = await confirm_promotion(
            task=str(body.get("task") or ""),
            stem=str(body.get("stem") or ""),
            from_version=str(body.get("from_version") or ""),
            to_version=str(body.get("to_version") or ""),
            active_report_path=str(body.get("active_report_path") or ""),
            candidate_report_path=str(body.get("candidate_report_path") or ""),
            confirmed_by=str(body.get("confirmed_by") or ""),
            confirm=bool(body.get("confirm")),
            force=bool(body.get("force")),
            notes=str(body.get("notes") or ""),
            epsilon=float(body.get("epsilon", 0.02)),
            cost_slack=float(body.get("cost_slack", 0.15)),
        )
    except (OSError, ValueError, json.JSONDecodeError) as e:
        raise HTTPException(status_code=400, detail=str(e)[:300]) from e
    if result.get("status") == "rejected":
        raise HTTPException(status_code=400, detail=result.get("error") or "rejected")
    return result


@router.get("/improve/inbox", tags=["Foundry"])
async def list_inbox_api() -> list[dict[str, Any]]:
    """List proposed eval cases under evals/_inbox/."""
    from src.foundry.improve.failure_collector import list_inbox_cases

    return await list_inbox_cases()


@router.get("/dashboard", tags=["Foundry"])
async def foundry_dashboard_json() -> dict[str, Any]:
    """JSON ops dashboard payload."""
    from src.foundry.dashboard import build_dashboard_payload

    return await build_dashboard_payload()


@router.post("/webhooks/alert", tags=["Foundry"])
async def alert_webhook(request: Request) -> JSONResponse:
    """Generic alert JSON intake → triage → pending job."""
    from src.config import get_settings
    from src.foundry.bus import get_event_bus
    from src.foundry.intake.alert_webhook import AlertWebhookIntake
    from src.foundry.jobs import create_job
    from src.foundry.triage import TriageAction, triage_event

    settings = get_settings()
    body = await request.body()
    headers = {k: v for k, v in request.headers.items()}
    secret = getattr(settings, "foundry_alert_webhook_secret", "") or ""
    intake = AlertWebhookIntake(webhook_secret=secret)
    result = await intake.adapt(
        body,
        headers=headers,
        trace_id=getattr(request.state, "trace_id", "") or "",
    )
    if not result.accepted:
        return JSONResponse(
            status_code=result.status_code or 401,
            content={"ok": False, "error": result.error},
        )

    created_jobs: list[str] = []
    dropped = 0
    for event in result.events:
        decision = triage_event(event)
        if decision.action == TriageAction.DROP or not decision.should_process:
            dropped += 1
            continue
        payload = dict(event.payload or {})
        task = decision.task or str(payload.pop("task", "") or "task1_cicd")
        pipeline_version = decision.pipeline_version or str(
            payload.pop("pipeline_version", "default")
        )
        payload.pop("_alert", None)
        if not settings.foundry_enable_jobs:
            continue
        record, created = await create_job(
            task=task,
            input_payload=payload,
            pipeline_version=pipeline_version,
            trace_id=event.trace_id or getattr(request.state, "trace_id", "") or "",
            status="pending",
        )
        created_jobs.append(record.job_id)
        if created:
            try:
                bus = get_event_bus()
                await bus.publish(
                    settings.foundry_topic,
                    {"job_id": record.job_id, "task": task, "source": "alert_webhook"},
                )
            except Exception as e:
                logger.warning("bus_publish_alert_failed", error=str(e)[:120])

    return JSONResponse(
        content={"ok": True, "jobs": created_jobs, "dropped": dropped, "meta": result.meta}
    )


@router.post("/intake/sec-watchlist/poll", tags=["Foundry"])
async def poll_sec_watchlist(limit_per_cik: int = 1) -> dict[str, Any]:
    """On-demand SEC watchlist poll → enqueue task3 jobs."""
    from src.foundry.intake.sec_watchlist import enqueue_watchlist_jobs

    return await enqueue_watchlist_jobs(limit_per_cik=limit_per_cik)


@router.post("/webhooks/github", tags=["Foundry"])
async def github_webhook(request: Request) -> JSONResponse:
    """GitHub webhook intake with HMAC signature verification.

    When ``FOUNDRY_GITHUB_WEBHOOK_SECRET`` is set, requests without a valid
    ``X-Hub-Signature-256`` are rejected with 401. Creates a pending job for
    actionable events (push / pull_request); worker executes them.
    """
    from src.config import get_settings
    from src.foundry.bus import get_event_bus
    from src.foundry.intake.github_webhook import GitHubWebhookIntake
    from src.foundry.jobs import create_job
    from src.foundry.triage import TriageAction, triage_event

    settings = get_settings()
    body = await request.body()
    headers = {k: v for k, v in request.headers.items()}
    secret = settings.foundry_github_webhook_secret or ""

    # If secret is configured, require verification (intake adapter enforces)
    intake = GitHubWebhookIntake(webhook_secret=secret)
    # Always pass raw bytes so HMAC can be verified when secret is set
    result = await intake.adapt(
        body,
        headers=headers,
        trace_id=getattr(request.state, "trace_id", "") or "",
    )
    if not result.accepted:
        return JSONResponse(
            status_code=result.status_code or 401,
            content={"ok": False, "error": result.error},
        )

    created_jobs: list[str] = []
    dropped = 0
    for event in result.events:
        decision = triage_event(event)
        if decision.action == TriageAction.DROP:
            dropped += 1
            continue
        if not decision.should_process:
            dropped += 1
            continue

        # Build job input from event payload (task field excluded from engine input)
        payload = dict(event.payload or {})
        task = decision.task or str(payload.pop("task", "") or "task1_cicd")
        pipeline_version = decision.pipeline_version or str(
            payload.pop("pipeline_version", "cicd-skill-1")
        )
        # Remove triage-only keys that engines don't need
        for k in ("github_event", "github_delivery", "repository", "skip"):
            payload.pop(k, None)

        if not settings.foundry_enable_jobs:
            # Still accept webhook but only log
            logger.info("github_webhook_jobs_disabled", task=task)
            continue

        record, created = await create_job(
            task=task,
            input_payload=payload,
            pipeline_version=pipeline_version,
            trace_id=event.trace_id or event.event_id,
            status="pending",
        )
        if created:
            created_jobs.append(record.job_id)
            try:
                bus = get_event_bus()
                await bus.publish(
                    settings.foundry_topic,
                    {"job_id": record.job_id, "task": task, "source": "github_webhook"},
                )
            except Exception as e:
                logger.warning("bus_publish_webhook_failed", error=str(e)[:120])
        else:
            created_jobs.append(record.job_id)

    return JSONResponse(
        content={
            "ok": True,
            "jobs": created_jobs,
            "dropped": dropped,
            "meta": result.meta,
        }
    )
