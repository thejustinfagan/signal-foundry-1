"""
Minimal Foundry CLI control surface.

Examples:
  python -m src.foundry.cli jobs list
  python -m src.foundry.cli jobs show <id>
  python -m src.foundry.cli jobs retry <id>
  python -m src.foundry.cli health
  python -m src.foundry.cli worker once
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any, Optional


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


async def _cmd_jobs_list(args: argparse.Namespace) -> int:
    from src.foundry.db import close_db, ensure_db_ready
    from src.foundry.jobs import list_jobs

    await ensure_db_ready()
    try:
        jobs = await list_jobs(status=args.status, task=args.task, limit=args.limit)
        rows = [
            {
                "job_id": j.job_id,
                "task": j.task,
                "status": j.status.value if hasattr(j.status, "value") else j.status,
                "cost_usd": j.cost_usd,
                "pack_id": j.pack_id,
                "created_at": j.created_at.isoformat() if j.created_at else None,
            }
            for j in jobs
        ]
        print(json.dumps(rows, indent=2, default=str))
        return 0
    finally:
        await close_db()


async def _cmd_jobs_show(args: argparse.Namespace) -> int:
    from src.foundry.db import close_db, ensure_db_ready
    from src.foundry.jobs import get_job, get_job_input

    await ensure_db_ready()
    try:
        job = await get_job(args.job_id)
        if job is None:
            print(f"Job not found: {args.job_id}", file=sys.stderr)
            return 1
        payload = job.model_dump()
        if args.with_input:
            payload["input"] = await get_job_input(args.job_id)
        print(json.dumps(payload, indent=2, default=str))
        return 0
    finally:
        await close_db()


async def _cmd_jobs_retry(args: argparse.Namespace) -> int:
    from src.foundry.db import close_db, ensure_db_ready
    from src.foundry.jobs import retry_job

    await ensure_db_ready()
    try:
        job = await retry_job(args.job_id)
        if job is None:
            print(f"Job not found: {args.job_id}", file=sys.stderr)
            return 1
        print(json.dumps(job.model_dump(), indent=2, default=str))
        return 0
    finally:
        await close_db()


async def _cmd_health(_args: argparse.Namespace) -> int:
    from src.foundry.db import close_db
    from src.foundry.health import check_readiness

    try:
        result = await check_readiness()
        print(json.dumps(result, indent=2, default=str))
        return 0 if result.get("ready") else 1
    finally:
        await close_db()


async def _cmd_outbox_list(args: argparse.Namespace) -> int:
    from src.foundry.db import close_db, ensure_db_ready
    from src.foundry.publish.outbox import list_outbox

    await ensure_db_ready()
    try:
        rows = await list_outbox(status=args.status, job_id=args.job_id, limit=args.limit)
        print(
            json.dumps(
                [
                    {
                        "outbox_id": r.outbox_id,
                        "job_id": r.job_id,
                        "channel": r.channel,
                        "status": r.status,
                        "attempts": r.attempts,
                        "last_error": r.last_error,
                    }
                    for r in rows
                ],
                indent=2,
            )
        )
        return 0
    finally:
        await close_db()


async def _cmd_worker(args: argparse.Namespace) -> int:
    from src.worker import worker_loop

    once = args.once or (getattr(args, "worker_cmd", None) == "once")
    return await worker_loop(
        worker_id=args.worker_id,
        poll_interval=args.poll_interval,
        once=once,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="foundry",
        description="Signal-Foundry control surface (jobs, health, worker)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # jobs
    jobs_p = sub.add_parser("jobs", help="Job operations")
    jobs_sub = jobs_p.add_subparsers(dest="jobs_cmd", required=True)

    list_p = jobs_sub.add_parser("list", help="List recent jobs")
    list_p.add_argument("--status", default=None)
    list_p.add_argument("--task", default=None)
    list_p.add_argument("--limit", type=int, default=20)
    list_p.set_defaults(func=lambda a: _run(_cmd_jobs_list(a)))

    show_p = jobs_sub.add_parser("show", help="Show one job")
    show_p.add_argument("job_id")
    show_p.add_argument("--with-input", action="store_true")
    show_p.set_defaults(func=lambda a: _run(_cmd_jobs_show(a)))

    retry_p = jobs_sub.add_parser("retry", help="Re-queue a job as pending")
    retry_p.add_argument("job_id")
    retry_p.set_defaults(func=lambda a: _run(_cmd_jobs_retry(a)))

    # health
    health_p = sub.add_parser("health", help="Readiness probe (JSON)")
    health_p.set_defaults(func=lambda a: _run(_cmd_health(a)))

    # outbox
    out_p = sub.add_parser("outbox", help="Outbox operations")
    out_sub = out_p.add_subparsers(dest="outbox_cmd", required=True)
    ol = out_sub.add_parser("list", help="List outbox rows")
    ol.add_argument("--status", default=None)
    ol.add_argument("--job-id", default=None)
    ol.add_argument("--limit", type=int, default=20)
    ol.set_defaults(func=lambda a: _run(_cmd_outbox_list(a)))

    # worker
    w = sub.add_parser("worker", help="Run the job worker")
    w.add_argument("worker_cmd", nargs="?", default="run", choices=["run", "once"])
    w.add_argument("--once", action="store_true", help="Process one job then exit")
    w.add_argument("--worker-id", default="worker-1")
    w.add_argument("--poll-interval", type=float, default=1.0)
    w.set_defaults(func=lambda a: _run(_cmd_worker(a)))

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    """Console script entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 2
    return int(func(args))


if __name__ == "__main__":
    sys.exit(main())
