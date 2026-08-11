"""
Minimal Foundry CLI control surface.

Examples:
  python -m src.foundry.cli jobs list
  python -m src.foundry.cli jobs show <id>
  python -m src.foundry.cli jobs retry <id>
  python -m src.foundry.cli health
  python -m src.foundry.cli worker once
  python -m src.foundry.cli improve run-nightly
  python -m src.foundry.cli improve status
  python -m src.foundry.cli improve list-inbox
  python -m src.foundry.cli improve promote --confirm ...
  python -m src.foundry.cli improve calibrate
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


async def _cmd_improve_nightly(args: argparse.Namespace) -> int:
    from src.foundry.db import close_db, ensure_db_ready
    from src.foundry.improve.scheduler import run_nightly

    await ensure_db_ready()
    try:
        status = await run_nightly(
            mode=args.mode,
            include_calibration=not args.no_calibration,
        )
        print(json.dumps(status, indent=2, default=str))
        guards = status.get("guards") or {}
        ok = all(
            [
                guards.get("task1_ok", True),
                guards.get("task2_ok", True),
                guards.get("task3_ok", True),
            ]
        )
        return 0 if ok else 1
    finally:
        await close_db()


async def _cmd_improve_status(args: argparse.Namespace) -> int:
    from src.foundry.db import close_db, ensure_db_ready
    from src.foundry.improve.scheduler import improve_status

    await ensure_db_ready()
    try:
        print(json.dumps(await improve_status(), indent=2, default=str))
        return 0
    finally:
        await close_db()


async def _cmd_improve_promote(args: argparse.Namespace) -> int:
    from src.foundry.db import close_db, ensure_db_ready
    from src.foundry.improve.promotion import confirm_promotion

    await ensure_db_ready()
    try:
        result = await confirm_promotion(
            task=args.task,
            stem=args.stem,
            from_version=args.from_version,
            to_version=args.to_version,
            active_report_path=args.active_report,
            candidate_report_path=args.candidate_report,
            confirmed_by=args.confirmed_by,
            confirm=bool(args.confirm),
            force=bool(args.force),
            notes=args.notes or "",
        )
        print(json.dumps(result, indent=2, default=str))
        return 0 if result.get("status") in ("promoted",) else 1
    finally:
        await close_db()


async def _cmd_improve_list_inbox(args: argparse.Namespace) -> int:
    from src.foundry.db import close_db, ensure_db_ready
    from src.foundry.improve.failure_collector import list_inbox_cases

    await ensure_db_ready()
    try:
        rows = await list_inbox_cases()
        print(json.dumps(rows, indent=2, default=str))
        return 0
    finally:
        await close_db()


async def _cmd_improve_calibrate(args: argparse.Namespace) -> int:
    from src.foundry.db import close_db, ensure_db_ready
    from src.foundry.improve.calibration import build_calibration_report

    await ensure_db_ready()
    try:
        report = await build_calibration_report(
            task=args.task,
            current_threshold=args.threshold,
            write=True,
        )
        print(json.dumps(report, indent=2, default=str))
        return 0
    finally:
        await close_db()


async def _cmd_intake_watchlist(args: argparse.Namespace) -> int:
    from src.foundry.db import close_db, ensure_db_ready
    from src.foundry.intake.sec_watchlist import enqueue_watchlist_jobs

    await ensure_db_ready()
    try:
        result = await enqueue_watchlist_jobs(
            watchlist_path=args.path,
            limit_per_cik=args.limit_per_cik,
        )
        print(json.dumps(result, indent=2, default=str))
        return 0
    finally:
        await close_db()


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

    # improve (Phase 3)
    imp = sub.add_parser("improve", help="Progressive improvement controller")
    imp_sub = imp.add_subparsers(dest="improve_cmd", required=True)

    rn = imp_sub.add_parser("run-nightly", help="Nightly/on-demand eval smoke + status")
    rn.add_argument(
        "--mode",
        default="smoke",
        choices=["smoke", "normalize_latest"],
        help="smoke=offline case-count reports (default); normalize_latest=latest results JSON",
    )
    rn.add_argument("--no-calibration", action="store_true")
    rn.set_defaults(func=lambda a: _run(_cmd_improve_nightly(a)))

    st = imp_sub.add_parser("status", help="Improvement controller status JSON")
    st.set_defaults(func=lambda a: _run(_cmd_improve_status(a)))

    pr = imp_sub.add_parser("promote", help="HITL prompt promotion (requires --confirm)")
    pr.add_argument("--task", required=True)
    pr.add_argument("--stem", required=True)
    pr.add_argument("--from-version", required=True)
    pr.add_argument("--to-version", required=True)
    pr.add_argument("--active-report", required=True)
    pr.add_argument("--candidate-report", required=True)
    pr.add_argument("--confirmed-by", required=True)
    pr.add_argument("--confirm", action="store_true", help="Required HITL confirmation")
    pr.add_argument("--force", action="store_true", help="Override floors (still needs --confirm)")
    pr.add_argument("--notes", default="")
    pr.set_defaults(func=lambda a: _run(_cmd_improve_promote(a)))

    li = imp_sub.add_parser("list-inbox", help="List proposed eval cases under evals/_inbox/")
    li.set_defaults(func=lambda a: _run(_cmd_improve_list_inbox(a)))

    cal = imp_sub.add_parser("calibrate", help="Build offline calibration report")
    cal.add_argument("--task", default=None)
    cal.add_argument("--threshold", type=float, default=0.55)
    cal.set_defaults(func=lambda a: _run(_cmd_improve_calibrate(a)))

    # intake (Phase 4)
    intake_p = sub.add_parser("intake", help="Intake adapters (watchlist poll)")
    intake_sub = intake_p.add_subparsers(dest="intake_cmd", required=True)
    wl = intake_sub.add_parser("sec-watchlist", help="Poll SEC watchlist → jobs")
    wl.add_argument("--limit-per-cik", type=int, default=1)
    wl.add_argument("--path", default=None, help="Override FOUNDRY_WATCHLIST_PATH")
    wl.set_defaults(func=lambda a: _run(_cmd_intake_watchlist(a)))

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
