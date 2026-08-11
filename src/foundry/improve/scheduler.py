"""
Improvement scheduler entry — ``foundry improve run-nightly``.

Designed for cron / GHA: smoke evals, optional calibration report, inbox status.
Does not auto-promote prompts.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from src.foundry.improve.calibration import build_calibration_report
from src.foundry.improve.eval_runner import count_eval_cases, run_all_tasks
from src.foundry.improve.failure_collector import list_inbox_cases
from src.foundry.improve.prompt_registry import list_registry
from src.foundry.improve.promotion import list_promotions
from src.shared.logger import get_logger

logger = get_logger("foundry.improve.scheduler")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def run_nightly(
    *,
    mode: str = "smoke",
    include_calibration: bool = True,
    results_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Execute nightly improvement pipeline (offline-safe by default).

    Steps:
      1. Run unified eval reports (smoke or normalize_latest)
      2. Optional calibration report
      3. Snapshot inbox + registry status
    """
    logger.info("nightly_improve_start", mode=mode)
    bundle = await run_all_tasks(mode=mode, results_dir=results_dir)

    calibration: Optional[dict[str, Any]] = None
    if include_calibration:
        try:
            calibration = await build_calibration_report(write=True)
        except Exception as e:
            logger.warning("nightly_calibration_failed", error=str(e)[:160])
            calibration = {"error": str(e)[:200]}

    inbox = await list_inbox_cases()
    # Filter to case proposals only (skip calibration json)
    inbox_cases = [
        c
        for c in inbox
        if isinstance(c, dict) and c.get("schema") == "foundry.inbox_case.v1"
    ]
    registry = await list_registry()
    promotions = await list_promotions(limit=20)

    status = {
        "schema": "foundry.nightly_status.v1",
        "created_at": _utcnow().isoformat(),
        "mode": mode,
        "eval_bundle_path": bundle.get("bundle_path"),
        "eval_case_counts": count_eval_cases(),
        "guards": bundle.get("guards"),
        "reports": [
            {
                "task": r.get("task"),
                "success_rate": r.get("success_rate"),
                "case_count": r.get("case_count"),
                "report_path": r.get("report_path"),
            }
            for r in bundle.get("reports") or []
        ],
        "calibration": {
            "ece": (calibration or {}).get("ece"),
            "sample_count": (calibration or {}).get("sample_count"),
            "report_path": (calibration or {}).get("report_path"),
            "auto_apply": False,
        }
        if calibration and "error" not in (calibration or {})
        else calibration,
        "inbox_proposed_count": len(inbox_cases),
        "registry_rows": len(registry),
        "recent_promotions": len(promotions),
        "auto_promote": False,
        "notes": "Prompt auto-promotion is OFF. Human confirm required.",
    }
    logger.info(
        "nightly_improve_done",
        bundle=bundle.get("bundle_path"),
        guards=status.get("guards"),
    )
    return status


async def improve_status() -> dict[str, Any]:
    """Snapshot improvement controller status for CLI/API."""
    counts = count_eval_cases()
    inbox = await list_inbox_cases()
    inbox_cases = [
        c
        for c in inbox
        if isinstance(c, dict) and c.get("schema") == "foundry.inbox_case.v1"
    ]
    registry = await list_registry()
    promotions = await list_promotions(limit=10)
    active = [r for r in registry if r.get("is_active")]
    return {
        "schema": "foundry.improve_status.v1",
        "created_at": _utcnow().isoformat(),
        "eval_case_counts": counts,
        "guards": {
            "task1_ok": counts.get("task1", 0) >= 8,
            "task2_ok": counts.get("task2", 0) >= 46,
            "task3_ok": counts.get("task3", 0) >= 37,
        },
        "inbox_proposed_count": len(inbox_cases),
        "active_prompts": active,
        "recent_promotions": promotions[:5],
        "auto_promote": False,
    }
