"""
Foundry worker entrypoint — claim jobs, triage, orchestrate, gate, publish.

Run:
  python -m src.worker
  python -m src.worker --once
  python -m src.foundry.cli worker once
"""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
import time
from typing import Any, Optional

from src.shared.logger import get_logger, setup_logging

logger = get_logger("foundry.worker")


async def process_one_job(
    *,
    worker_id: str = "worker-1",
    orchestrator: Any = None,
    publish: bool = True,
) -> Optional[dict[str, Any]]:
    """Claim and process a single pending job end-to-end.

    Returns a summary dict, or None if no job was available.
    """
    from src.config import get_settings
    from src.foundry.db import ensure_db_ready
    from src.foundry.gates import evaluate_publish_gate
    from src.foundry.jobs import (
        claim_next_job,
        complete_job,
        fail_job,
        get_job_input,
        mark_job_skipped,
    )
    from src.foundry.orchestrator import Orchestrator, get_orchestrator
    from src.foundry.packs import write_evidence_pack
    from src.foundry.publish.outbox import (
        enqueue_outbox,
        is_content_hash_published,
        process_outbox_once,
    )
    from src.foundry.schemas import JobStatus
    from src.foundry.triage import TriageAction, triage_job

    await ensure_db_ready()
    settings = get_settings()
    orch: Orchestrator = orchestrator or get_orchestrator()

    job = await claim_next_job(worker_id=worker_id)
    if job is None:
        return None

    job_id = job.job_id
    input_payload = await get_job_input(job_id) or {}
    # Strip internal routing keys that may have been flattened into input
    task = job.task
    pipeline_version = job.pipeline_version or "default"

    # Idempotent: if somehow already success (race), skip engine
    if job.status == JobStatus.SUCCESS:
        logger.info("job_already_success", job_id=job_id)
        return {"job_id": job_id, "status": "success", "skipped": True, "reason": "already_success"}

    triage = triage_job(task, input_payload, pipeline_version=pipeline_version)
    if triage.action == TriageAction.DROP:
        await mark_job_skipped(
            job_id,
            reason="triage_drop",
            result_summary={"triage": triage.reasons, "skipped": True},
        )
        return {
            "job_id": job_id,
            "status": "cancelled",
            "skipped": True,
            "reason": "triage_drop",
            "triage": triage.reasons,
        }
    if triage.action == TriageAction.DEFER:
        # Put back to pending for later (simple: complete as cancelled defer? or re-pending)
        from src.foundry.jobs import retry_job

        await retry_job(job_id)
        return {
            "job_id": job_id,
            "status": "pending",
            "skipped": True,
            "reason": "triage_defer",
            "triage": triage.reasons,
        }

    start = time.monotonic()
    try:
        result = await orch.execute(
            task,
            input_payload,
            trace_id=job.trace_id or job_id,
            pipeline_version=pipeline_version,
        )
    except Exception as e:
        await fail_job(
            job_id,
            failure_type="orchestrator_error",
            failure_modes=["orchestrator_error"],
            result_summary={"error": str(e)[:500]},
            latency_ms=(time.monotonic() - start) * 1000,
        )
        return {"job_id": job_id, "status": "failed", "error": str(e)[:200]}

    # Evidence pack
    pack_id = None
    content_hash = ""
    try:
        pack_meta = await write_evidence_pack(
            task=task,
            trace_id=job.trace_id or job_id,
            input_payload=input_payload,
            status=result.status,
            result=result.result_summary,
            model_id=result.model_id,
            pipeline_version=pipeline_version,
            failure_type=result.failure_type,
            failure_modes=result.failure_modes,
            cost_usd=result.cost_usd,
            latency_ms=result.latency_ms,
            stages_used=result.stages_used,
            extras={"worker_id": worker_id, "triage": triage.reasons},
        )
        pack_id = pack_meta.pack_id
        content_hash = pack_meta.content_hash
    except Exception as e:
        logger.warning("worker_pack_failed", job_id=job_id, error=str(e)[:200])

    # Complete job record
    final_status = result.status
    if final_status == JobStatus.FAILED.value:
        await fail_job(
            job_id,
            failure_type=result.failure_type or "engine_failed",
            failure_modes=result.failure_modes,
            result_summary=result.result_summary,
            cost_usd=result.cost_usd,
            latency_ms=result.latency_ms,
        )
        return {
            "job_id": job_id,
            "status": "failed",
            "pack_id": pack_id,
            "cost_usd": result.cost_usd,
        }

    await complete_job(
        job_id,
        status=final_status,
        result_summary=result.result_summary,
        pack_id=pack_id,
        cost_usd=result.cost_usd,
        latency_ms=result.latency_ms,
        failure_modes=result.failure_modes,
    )

    # Gates + outbox
    gate_allowed = False
    gate_reasons: list[str] = []
    outbox_ids: list[str] = []
    if publish:
        budget_cap = float(getattr(settings, "max_cost_per_request_usd", 2.0) or 2.0)
        already = await is_content_hash_published(content_hash) if content_hash else False
        gate = evaluate_publish_gate(
            task=task,
            status=final_status,
            cost_usd=result.cost_usd,
            budget_cap=budget_cap,
            content_hash=content_hash,
            already_published=already,
            input_payload=input_payload,
            result_summary=result.result_summary,
            confidence=result.confidence,
            job=job,
            block_unverified_task2=bool(
                getattr(settings, "foundry_block_unverified_task2", True)
            ),
        )
        gate_allowed = gate.allowed
        gate_reasons = list(gate.reasons)

        if gate.allowed:
            publish_payload = {
                "job_id": job_id,
                "task": task,
                "status": final_status,
                "pack_id": pack_id,
                "content_hash": content_hash,
                "result_summary": result.result_summary,
                "cost_usd": result.cost_usd,
                "trace_id": job.trace_id,
            }
            channels: list[tuple[str, str]] = []
            fs_dir = getattr(settings, "foundry_publish_dir", "") or ""
            if fs_dir:
                channels.append(("filesystem", fs_dir))
            webhook_url = getattr(settings, "foundry_webhook_url", "") or ""
            if webhook_url:
                channels.append(("webhook", webhook_url))
            # Always enqueue filesystem under evidence pack parent if no channels configured
            if not channels:
                channels.append(
                    (
                        "filesystem",
                        fs_dir or os.path.join(settings.evidence_pack_dir, "_published"),
                    )
                )

            for channel, target in channels:
                rec = await enqueue_outbox(
                    job_id=job_id,
                    channel=channel,
                    payload=publish_payload,
                    content_hash=content_hash,
                    target=target,
                    max_attempts=int(getattr(settings, "foundry_outbox_max_attempts", 3) or 3),
                )
                outbox_ids.append(rec.outbox_id)
                # Immediate first delivery attempt
                await process_outbox_once(
                    outbox_id=rec.outbox_id,
                    webhook_url=webhook_url,
                    webhook_secret=getattr(settings, "foundry_webhook_secret", "") or "",
                    publish_dir=target if channel == "filesystem" else fs_dir,
                )
        else:
            logger.info("gate_blocked_publish", job_id=job_id, reasons=gate_reasons)

    return {
        "job_id": job_id,
        "status": final_status,
        "pack_id": pack_id,
        "content_hash": content_hash,
        "cost_usd": result.cost_usd,
        "gate_allowed": gate_allowed,
        "gate_reasons": gate_reasons,
        "outbox_ids": outbox_ids,
        "triage": triage.reasons,
    }


async def worker_loop(
    *,
    worker_id: str = "worker-1",
    poll_interval: float = 1.0,
    once: bool = False,
    orchestrator: Any = None,
) -> int:
    """Poll for jobs until stopped. Returns process exit code."""
    from src.config import get_settings
    from src.foundry.db import close_db, ensure_db_ready
    from src.foundry.publish.outbox import process_outbox_once

    settings = get_settings()
    interval = poll_interval
    if interval <= 0:
        interval = float(getattr(settings, "foundry_worker_poll_interval", 1.0) or 1.0)

    await ensure_db_ready()
    logger.info("worker_start", worker_id=worker_id, once=once, poll_interval=interval)

    stop = asyncio.Event()

    def _handle_sig(*_args: Any) -> None:
        logger.info("worker_signal_stop")
        stop.set()

    try:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, _handle_sig)
            except NotImplementedError:
                pass  # Windows
    except Exception:
        pass

    processed = 0
    try:
        while not stop.is_set():
            summary = await process_one_job(worker_id=worker_id, orchestrator=orchestrator)
            if summary is not None:
                processed += 1
                logger.info("worker_job_done", **{k: v for k, v in summary.items() if k != "result"})
                if once:
                    break
            else:
                # Drain outbox while idle
                try:
                    await process_outbox_once(
                        webhook_url=getattr(settings, "foundry_webhook_url", "") or "",
                        webhook_secret=getattr(settings, "foundry_webhook_secret", "") or "",
                        publish_dir=getattr(settings, "foundry_publish_dir", "") or "",
                    )
                except Exception as e:
                    logger.warning("outbox_drain_error", error=str(e)[:120])
                if once:
                    break
                try:
                    await asyncio.wait_for(stop.wait(), timeout=interval)
                except asyncio.TimeoutError:
                    pass
    finally:
        await close_db()
        logger.info("worker_stop", worker_id=worker_id, processed=processed)

    return 0


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entry for ``python -m src.worker``."""
    parser = argparse.ArgumentParser(description="Signal-Foundry job worker")
    parser.add_argument("--once", action="store_true", help="Process at most one job then exit")
    parser.add_argument("--worker-id", default=os.environ.get("FOUNDRY_WORKER_ID", "worker-1"))
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=float(os.environ.get("FOUNDRY_WORKER_POLL_INTERVAL", "1.0")),
    )
    parser.add_argument("--log-level", default=os.environ.get("LOG_LEVEL", "INFO"))
    args = parser.parse_args(argv)

    setup_logging(args.log_level)
    return asyncio.run(
        worker_loop(
            worker_id=args.worker_id,
            poll_interval=args.poll_interval,
            once=args.once,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
