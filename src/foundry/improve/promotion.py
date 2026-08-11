"""
HITL prompt promotion — compare A/B eval reports, enforce floors, audit.

Auto-promotion WITHOUT human is **off by default** and not implemented as a
default path. Callers must pass ``confirm=True`` and ``confirmed_by``.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select

from src.foundry.db import ensure_db_ready, get_session_factory
from src.foundry.improve.prompt_registry import set_active_version
from src.foundry.models import PromotionEventRow
from src.shared.logger import get_logger

logger = get_logger("foundry.improve.promotion")

# Default floors
DEFAULT_EPSILON = 0.02  # allow 2pp success_rate regression
DEFAULT_COST_SLACK = 0.15  # allow 15% cost increase
CRITICAL_TAGS = frozenset({"edge_case", "grounding"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def load_eval_report(path: str | Path) -> dict[str, Any]:
    """Load a unified EvalReport JSON (or task-native summary)."""
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Eval report must be a JSON object: {p}")
    return data


def _success_rate(report: dict[str, Any]) -> float:
    """Extract success_rate from unified or legacy report shapes."""
    if "success_rate" in report and report["success_rate"] is not None:
        return float(report["success_rate"])
    metrics = report.get("metrics") or {}
    if isinstance(metrics, dict) and "success_rate" in metrics:
        return float(metrics["success_rate"])
    summary = report.get("summary") or {}
    if isinstance(summary, dict) and "success_rate" in summary:
        return float(summary["success_rate"])
    # Derive from cases if present
    cases = report.get("cases") or report.get("results") or []
    if cases and isinstance(cases, list):
        passed = 0
        total = 0
        for c in cases:
            if not isinstance(c, dict):
                continue
            total += 1
            if c.get("passed") is True or c.get("success") is True:
                passed += 1
            elif float(c.get("score", 0) or 0) >= 0.99:
                passed += 1
        if total:
            return passed / total
    return 0.0


def _avg_cost(report: dict[str, Any]) -> float:
    if "avg_cost_usd" in report and report["avg_cost_usd"] is not None:
        return float(report["avg_cost_usd"])
    metrics = report.get("metrics") or {}
    if isinstance(metrics, dict) and metrics.get("avg_cost_usd") is not None:
        return float(metrics["avg_cost_usd"])
    summary = report.get("summary") or {}
    if isinstance(summary, dict) and summary.get("avg_cost_usd") is not None:
        return float(summary["avg_cost_usd"])
    if "total_cost_usd" in report and report.get("case_count"):
        n = max(1, int(report["case_count"]))
        return float(report["total_cost_usd"]) / n
    return 0.0


def _tag_success_rates(report: dict[str, Any]) -> dict[str, float]:
    """Per-tag success rate from case-level tags when available."""
    cases = report.get("cases") or report.get("results") or []
    buckets: dict[str, list[bool]] = {}
    for c in cases:
        if not isinstance(c, dict):
            continue
        tags = c.get("tags") or []
        if isinstance(c.get("difficulty"), str):
            tags = list(tags) + [c["difficulty"]]
        passed = bool(
            c.get("passed") is True
            or c.get("success") is True
            or float(c.get("score", 0) or 0) >= 0.99
        )
        for t in tags:
            t_norm = str(t).strip().lower()
            if not t_norm:
                continue
            buckets.setdefault(t_norm, []).append(passed)
    return {
        tag: (sum(1 for x in vals if x) / len(vals) if vals else 0.0)
        for tag, vals in buckets.items()
    }


def evaluate_promotion_floors(
    active_report: dict[str, Any],
    candidate_report: dict[str, Any],
    *,
    epsilon: float = DEFAULT_EPSILON,
    cost_slack: float = DEFAULT_COST_SLACK,
    critical_tags: Optional[set[str]] = None,
) -> dict[str, Any]:
    """Compare candidate vs active against promotion floors (no side effects).

    Promote only if:
      1. success_rate(new) >= success_rate(active) - ε
      2. no critical regression on held-out tags (edge_case, grounding)
      3. avg_cost(new) <= avg_cost(active) * (1 + cost_slack)

    Returns dict with ``allowed``, ``reasons``, and metric deltas.
    """
    tags = critical_tags if critical_tags is not None else set(CRITICAL_TAGS)
    sr_a = _success_rate(active_report)
    sr_c = _success_rate(candidate_report)
    cost_a = _avg_cost(active_report)
    cost_c = _avg_cost(candidate_report)

    reasons: list[str] = []
    allowed = True

    # Floor 1: success rate
    if sr_c < sr_a - float(epsilon):
        allowed = False
        reasons.append(
            f"success_rate regression: candidate={sr_c:.4f} < active={sr_a:.4f} - ε={epsilon}"
        )
    else:
        reasons.append(f"success_rate ok: candidate={sr_c:.4f} active={sr_a:.4f} ε={epsilon}")

    # Floor 2: critical tags
    tags_a = _tag_success_rates(active_report)
    tags_c = _tag_success_rates(candidate_report)
    for tag in tags:
        if tag not in tags_a and tag not in tags_c:
            continue
        a_rate = tags_a.get(tag, 1.0)
        c_rate = tags_c.get(tag, 0.0)
        # Critical: any drop beyond epsilon is a regression
        if c_rate < a_rate - float(epsilon):
            allowed = False
            reasons.append(
                f"critical tag regression '{tag}': candidate={c_rate:.4f} < active={a_rate:.4f}"
            )
        else:
            reasons.append(f"critical tag ok '{tag}': candidate={c_rate:.4f} active={a_rate:.4f}")

    # Floor 3: cost
    cost_ceiling = cost_a * (1.0 + float(cost_slack)) if cost_a > 0 else float("inf")
    if cost_a > 0 and cost_c > cost_ceiling:
        allowed = False
        reasons.append(
            f"cost over budget: candidate={cost_c:.6f} > ceiling={cost_ceiling:.6f} "
            f"(active={cost_a:.6f}, slack={cost_slack})"
        )
    else:
        reasons.append(
            f"cost ok: candidate={cost_c:.6f} active={cost_a:.6f} slack={cost_slack}"
        )

    return {
        "allowed": allowed,
        "reasons": reasons,
        "metrics": {
            "success_rate_active": sr_a,
            "success_rate_candidate": sr_c,
            "avg_cost_active": cost_a,
            "avg_cost_candidate": cost_c,
            "epsilon": epsilon,
            "cost_slack": cost_slack,
            "tag_rates_active": tags_a,
            "tag_rates_candidate": tags_c,
        },
    }


async def propose_promotion(
    *,
    task: str,
    stem: str,
    from_version: str,
    to_version: str,
    active_report_path: str,
    candidate_report_path: str,
    epsilon: float = DEFAULT_EPSILON,
    cost_slack: float = DEFAULT_COST_SLACK,
) -> dict[str, Any]:
    """Evaluate floors and return a proposal (does not activate)."""
    active = load_eval_report(active_report_path)
    candidate = load_eval_report(candidate_report_path)
    floors = evaluate_promotion_floors(
        active, candidate, epsilon=epsilon, cost_slack=cost_slack
    )
    return {
        "status": "proposed" if floors["allowed"] else "blocked",
        "task": task,
        "stem": stem,
        "from_version": from_version,
        "to_version": to_version,
        "active_report_path": active_report_path,
        "candidate_report_path": candidate_report_path,
        "floors": floors,
        "requires_human_confirm": True,
        "auto_promote": False,
    }


async def confirm_promotion(
    *,
    task: str,
    stem: str,
    from_version: str,
    to_version: str,
    active_report_path: str,
    candidate_report_path: str,
    confirmed_by: str,
    confirm: bool = False,
    force: bool = False,
    epsilon: float = DEFAULT_EPSILON,
    cost_slack: float = DEFAULT_COST_SLACK,
    notes: str = "",
) -> dict[str, Any]:
    """Apply promotion only with explicit human confirm=True.

    If floors fail and force=False, returns blocked without writing active pointer.
    force=True still requires confirm=True (never silent).
    """
    if not confirm:
        return {
            "status": "rejected",
            "error": "HITL confirm required. Pass confirm=True and confirmed_by.",
            "auto_promote": False,
        }
    if not (confirmed_by or "").strip():
        return {
            "status": "rejected",
            "error": "confirmed_by is required for audit trail.",
        }

    active = load_eval_report(active_report_path)
    candidate = load_eval_report(candidate_report_path)
    floors = evaluate_promotion_floors(
        active, candidate, epsilon=epsilon, cost_slack=cost_slack
    )

    if not floors["allowed"] and not force:
        await _write_audit(
            stem=stem,
            task=task,
            from_version=from_version,
            to_version=to_version,
            action="reject",
            confirmed_by=confirmed_by,
            active_report_path=active_report_path,
            candidate_report_path=candidate_report_path,
            floors=floors,
            notes=notes or "floors not met",
        )
        return {
            "status": "blocked",
            "floors": floors,
            "message": "Promotion blocked by floors; use force=True only with human intent.",
        }

    # Activate new version
    active_row = await set_active_version(task, stem, to_version)
    event = await _write_audit(
        stem=stem,
        task=task,
        from_version=from_version,
        to_version=to_version,
        action="promote",
        confirmed_by=confirmed_by,
        active_report_path=active_report_path,
        candidate_report_path=candidate_report_path,
        floors=floors,
        notes=notes,
    )
    logger.info(
        "prompt_promoted",
        task=task,
        stem=stem,
        from_version=from_version,
        to_version=to_version,
        confirmed_by=confirmed_by,
        forced=force and not floors["allowed"],
    )
    return {
        "status": "promoted",
        "active": active_row,
        "event": event,
        "floors": floors,
        "reversible": True,
        "rollback_to": from_version,
    }


async def rollback_promotion(
    *,
    task: str,
    stem: str,
    to_version: str,
    confirmed_by: str,
    confirm: bool = False,
    notes: str = "",
) -> dict[str, Any]:
    """Rollback active pointer to a previous version (HITL)."""
    if not confirm or not (confirmed_by or "").strip():
        return {
            "status": "rejected",
            "error": "HITL confirm + confirmed_by required for rollback.",
        }
    from src.foundry.improve.prompt_registry import get_active_version

    prev = await get_active_version(task, stem)
    from_version = (prev or {}).get("version", "")
    active_row = await set_active_version(task, stem, to_version)
    event = await _write_audit(
        stem=stem,
        task=task,
        from_version=str(from_version or ""),
        to_version=to_version,
        action="rollback",
        confirmed_by=confirmed_by,
        active_report_path="",
        candidate_report_path="",
        floors={},
        notes=notes,
    )
    return {"status": "rolled_back", "active": active_row, "event": event}


async def _write_audit(
    *,
    stem: str,
    task: str,
    from_version: str,
    to_version: str,
    action: str,
    confirmed_by: str,
    active_report_path: str,
    candidate_report_path: str,
    floors: dict[str, Any],
    notes: str,
) -> dict[str, Any]:
    await ensure_db_ready()
    event_id = str(uuid.uuid4())
    factory = get_session_factory()
    async with factory() as session:
        row = PromotionEventRow(
            event_id=event_id,
            stem=stem,
            task=task,
            from_version=from_version,
            to_version=to_version,
            action=action,
            confirmed_by=confirmed_by,
            active_report_path=active_report_path,
            candidate_report_path=candidate_report_path,
            floors_json=json.dumps(floors, default=str),
            notes=notes or "",
            created_at=_utcnow(),
        )
        session.add(row)
        await session.commit()
    return {
        "event_id": event_id,
        "action": action,
        "stem": stem,
        "from_version": from_version,
        "to_version": to_version,
        "confirmed_by": confirmed_by,
    }


async def list_promotions(limit: int = 50) -> list[dict[str, Any]]:
    await ensure_db_ready()
    factory = get_session_factory()
    async with factory() as session:
        rows = (
            await session.execute(
                select(PromotionEventRow)
                .order_by(PromotionEventRow.id.desc())
                .limit(limit)
            )
        ).scalars().all()
        return [
            {
                "event_id": r.event_id,
                "stem": r.stem,
                "task": r.task,
                "from_version": r.from_version,
                "to_version": r.to_version,
                "action": r.action,
                "confirmed_by": r.confirmed_by,
                "active_report_path": r.active_report_path,
                "candidate_report_path": r.candidate_report_path,
                "floors": json.loads(r.floors_json or "{}"),
                "notes": r.notes,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
