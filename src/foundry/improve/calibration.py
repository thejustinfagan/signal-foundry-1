"""
Confidence calibration store + offline reliability / ECE-style report.

Stores (confidence, outcome) samples; suggests threshold deltas but **never**
auto-applies them.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select

from src.foundry.db import ensure_db_ready, get_session_factory
from src.foundry.models import CalibrationSampleRow
from src.shared.logger import get_logger

logger = get_logger("foundry.improve.calibration")

_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_REPORT_DIR = _REPO_ROOT / "evals" / "_inbox" / "calibration"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def record_sample(
    *,
    task: str,
    confidence: float,
    outcome_success: bool,
    trace_id: str = "",
    label: str = "",
    source: str = "run",
    meta: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Persist one calibration sample."""
    conf = max(0.0, min(1.0, float(confidence)))
    await ensure_db_ready()
    factory = get_session_factory()
    async with factory() as session:
        row = CalibrationSampleRow(
            task=task,
            trace_id=trace_id,
            confidence=conf,
            outcome_success=1 if outcome_success else 0,
            label=label or "",
            source=source,
            created_at=_utcnow(),
            meta_json=json.dumps(meta or {}, default=str),
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
        return {
            "id": row.id,
            "task": task,
            "confidence": conf,
            "outcome_success": bool(outcome_success),
        }


async def list_samples(
    task: Optional[str] = None,
    limit: int = 10_000,
) -> list[dict[str, Any]]:
    await ensure_db_ready()
    factory = get_session_factory()
    async with factory() as session:
        q = select(CalibrationSampleRow).order_by(CalibrationSampleRow.id.desc()).limit(limit)
        if task:
            q = q.where(CalibrationSampleRow.task == task)
        rows = (await session.execute(q)).scalars().all()
        return [
            {
                "id": r.id,
                "task": r.task,
                "trace_id": r.trace_id,
                "confidence": r.confidence,
                "outcome_success": bool(r.outcome_success),
                "label": r.label,
                "source": r.source,
            }
            for r in rows
        ]


def reliability_bins(
    samples: list[dict[str, Any]],
    *,
    n_bins: int = 10,
) -> list[dict[str, Any]]:
    """Group samples into equal-width confidence bins; compute accuracy per bin."""
    if n_bins < 2:
        n_bins = 10
    bins: list[dict[str, Any]] = []
    for i in range(n_bins):
        lo = i / n_bins
        hi = (i + 1) / n_bins
        in_bin = [
            s
            for s in samples
            if lo <= float(s.get("confidence", 0)) < hi
            or (i == n_bins - 1 and float(s.get("confidence", 0)) == 1.0)
        ]
        n = len(in_bin)
        if n == 0:
            bins.append(
                {
                    "bin": i,
                    "lo": lo,
                    "hi": hi,
                    "count": 0,
                    "avg_confidence": None,
                    "accuracy": None,
                    "gap": None,
                }
            )
            continue
        avg_conf = sum(float(s["confidence"]) for s in in_bin) / n
        acc = sum(1 for s in in_bin if s.get("outcome_success")) / n
        bins.append(
            {
                "bin": i,
                "lo": round(lo, 4),
                "hi": round(hi, 4),
                "count": n,
                "avg_confidence": round(avg_conf, 4),
                "accuracy": round(acc, 4),
                "gap": round(avg_conf - acc, 4),
            }
        )
    return bins


def expected_calibration_error(
    samples: list[dict[str, Any]],
    *,
    n_bins: int = 10,
) -> float:
    """ECE = sum_b (|B_b|/n) * |acc(B_b) - conf(B_b)|."""
    if not samples:
        return 0.0
    bins = reliability_bins(samples, n_bins=n_bins)
    n = len(samples)
    ece = 0.0
    for b in bins:
        if not b["count"]:
            continue
        ece += (b["count"] / n) * abs(float(b["gap"] or 0.0))
    return round(ece, 6)


def suggest_threshold_delta(
    samples: list[dict[str, Any]],
    *,
    current_threshold: float = 0.55,
    target_precision: float = 0.9,
) -> dict[str, Any]:
    """Suggest a threshold delta from offline samples — never auto-applied.

    Simple heuristic: if samples above current_threshold have low accuracy,
    raise threshold; if high accuracy and many rejects below, lower slightly.
    """
    if not samples:
        return {
            "current_threshold": current_threshold,
            "suggested_threshold": current_threshold,
            "delta": 0.0,
            "auto_apply": False,
            "reason": "no samples",
        }

    above = [s for s in samples if float(s["confidence"]) >= current_threshold]
    if not above:
        return {
            "current_threshold": current_threshold,
            "suggested_threshold": current_threshold,
            "delta": 0.0,
            "auto_apply": False,
            "reason": "no samples above threshold",
        }
    prec = sum(1 for s in above if s.get("outcome_success")) / len(above)
    suggested = current_threshold
    reason = "precision within band"
    if prec < target_precision - 0.05:
        suggested = min(0.95, current_threshold + 0.05)
        reason = f"precision {prec:.3f} < target {target_precision:.3f}; raise threshold"
    elif prec > target_precision + 0.05 and current_threshold > 0.3:
        suggested = max(0.3, current_threshold - 0.03)
        reason = f"precision {prec:.3f} >> target; can lower slightly"
    return {
        "current_threshold": current_threshold,
        "suggested_threshold": round(suggested, 4),
        "delta": round(suggested - current_threshold, 4),
        "observed_precision_above": round(prec, 4),
        "target_precision": target_precision,
        "auto_apply": False,
        "reason": reason,
    }


async def build_calibration_report(
    *,
    task: Optional[str] = None,
    n_bins: int = 10,
    current_threshold: float = 0.55,
    write: bool = True,
    report_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Build offline reliability report; optionally write JSON under inbox/calibration."""
    samples = await list_samples(task=task, limit=50_000)
    bins = reliability_bins(samples, n_bins=n_bins)
    ece = expected_calibration_error(samples, n_bins=n_bins)
    suggestion = suggest_threshold_delta(samples, current_threshold=current_threshold)
    report: dict[str, Any] = {
        "schema": "foundry.calibration_report.v1",
        "task": task or "all",
        "sample_count": len(samples),
        "n_bins": n_bins,
        "ece": ece,
        "bins": bins,
        "threshold_suggestion": suggestion,
        "auto_apply": False,
        "created_at": _utcnow().isoformat(),
    }
    if write:
        dest = Path(report_dir) if report_dir else DEFAULT_REPORT_DIR
        dest.mkdir(parents=True, exist_ok=True)
        slug = (task or "all").replace("/", "_")
        ts = _utcnow().strftime("%Y%m%dT%H%M%SZ")
        path = dest / f"calibration_{slug}_{ts}.json"
        path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        report["report_path"] = str(path)
        logger.info("calibration_report_written", path=str(path), ece=ece, n=len(samples))
    return report
