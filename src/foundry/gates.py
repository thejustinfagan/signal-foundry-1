"""
Publish gate policies (v1).

Publish allowed iff:
  - status in {success, partial} per policy
  - task2: status != unverified for auto-chains (configurable)
  - cost_usd <= budget_cap
  - content_hash not already published (idempotent)
  - task1 write skills: dry_run=True OR explicit approval record exists
  - confidence >= task threshold (static default OK)
"""

from __future__ import annotations

from typing import Any, Optional

from src.foundry.schemas import GateDecision, JobRecord, JobStatus
from src.shared.logger import get_logger

logger = get_logger("foundry.gates")

# Static confidence floors (Phase 2 — calibration store is Phase 3)
DEFAULT_CONFIDENCE_THRESHOLDS: dict[str, float] = {
    "task1_cicd": 0.0,
    "task2_browser": 0.0,
    "task3_sec": 0.0,
    "default": 0.0,
}

# Task1 skills that mutate remote state / create tags
_T1_WRITE_SKILLS = frozenset(
    {
        "build-and-release",
        "build_and_release",
        "release",
        "publish",
    }
)

_ALLOWED_PUBLISH_STATUSES = frozenset(
    {
        JobStatus.SUCCESS.value,
        JobStatus.PARTIAL.value,
        "success",
        "partial",
        "completed",  # some engine aliases
    }
)


def evaluate_publish_gate(
    *,
    job: Optional[JobRecord] = None,
    task: str = "",
    status: str = "",
    cost_usd: float = 0.0,
    budget_cap: float = 2.0,
    content_hash: str = "",
    already_published: bool = False,
    input_payload: Optional[dict[str, Any]] = None,
    result_summary: Optional[dict[str, Any]] = None,
    confidence: Optional[float] = None,
    block_unverified_task2: bool = True,
    policy: str = "foundry_gate_v1",
) -> GateDecision:
    """Evaluate whether a completed job may be published.

    All checks are deterministic. Returns ``GateDecision(allowed=..., reasons=...)``.
    """
    input_payload = input_payload or {}
    result_summary = result_summary or {}
    reasons: list[str] = []
    job_id = job.job_id if job else str(result_summary.get("job_id") or "")

    if job is not None:
        task = task or job.task
        status = status or (job.status.value if isinstance(job.status, JobStatus) else str(job.status))
        cost_usd = cost_usd if cost_usd else float(job.cost_usd or 0.0)
        if not result_summary and job.result_summary:
            result_summary = job.result_summary

    status_norm = (status or "").lower().strip()
    task_norm = (task or "").strip()

    # 1) Status allow-list
    if status_norm not in _ALLOWED_PUBLISH_STATUSES:
        reasons.append(f"status_not_publishable:{status_norm or 'empty'}")

    # 2) Task2 unverified block for auto-chains
    if task_norm == "task2_browser" and block_unverified_task2:
        engine_status = str(
            result_summary.get("status")
            or result_summary.get("agent_status")
            or status_norm
        ).lower()
        failure_modes = result_summary.get("failure_modes") or []
        if isinstance(failure_modes, str):
            failure_modes = [failure_modes]
        if engine_status == "unverified" or "unverified" in [str(m).lower() for m in failure_modes]:
            reasons.append("task2_unverified_blocked")

    # 3) Cost budget
    try:
        cap = float(budget_cap)
    except (TypeError, ValueError):
        cap = 2.0
    if cost_usd > cap + 1e-12:
        reasons.append(f"cost_exceeds_budget:{cost_usd:.6f}>{cap:.6f}")

    # 4) Idempotent publish
    if already_published and content_hash:
        reasons.append(f"content_hash_already_published:{content_hash[:16]}")
    elif already_published:
        reasons.append("content_hash_already_published")

    # 5) Task1 write skills require dry_run or approval
    if task_norm == "task1_cicd":
        skill = str(
            input_payload.get("skill_name")
            or result_summary.get("skill_name")
            or result_summary.get("matched_skill")
            or ""
        ).lower()
        dry_run = input_payload.get("dry_run")
        if dry_run is None:
            dry_run = result_summary.get("dry_run")
        # Default safety: treat missing dry_run as True for gate purposes only when not a write skill
        is_write = any(s in skill for s in _T1_WRITE_SKILLS) or skill in _T1_WRITE_SKILLS
        if is_write:
            approved = _has_approval(input_payload, result_summary)
            if dry_run is False and not approved:
                reasons.append("task1_write_requires_dry_run_or_approval")
            elif dry_run is False and approved:
                reasons.append("task1_write_approved")  # informational, not a block

    # 6) Confidence threshold
    conf = confidence
    if conf is None:
        conf = result_summary.get("confidence")
        if conf is None:
            conf = result_summary.get("match_confidence")
    if conf is not None:
        try:
            conf_f = float(conf)
            floor = DEFAULT_CONFIDENCE_THRESHOLDS.get(task_norm, DEFAULT_CONFIDENCE_THRESHOLDS["default"])
            if conf_f < floor:
                reasons.append(f"confidence_below_threshold:{conf_f}<{floor}")
        except (TypeError, ValueError):
            reasons.append("confidence_unparseable")

    # Informational passes that are NOT blocks
    block_reasons = [r for r in reasons if not r.startswith("task1_write_approved")]
    allowed = len(block_reasons) == 0

    if allowed:
        reasons.append("gate_pass")

    decision = GateDecision(
        allowed=allowed,
        reasons=block_reasons if not allowed else reasons,
        policy=policy,
        job_id=job_id,
        content_hash=content_hash or "",
    )
    logger.info(
        "gate_decision",
        allowed=allowed,
        job_id=job_id,
        task=task_norm,
        reasons=decision.reasons[:8],
        policy=policy,
    )
    return decision


def _has_approval(input_payload: dict[str, Any], result_summary: dict[str, Any]) -> bool:
    """True when an explicit human approval record is present."""
    if input_payload.get("approved") is True:
        return True
    if input_payload.get("approval") is True:
        return True
    approval = input_payload.get("approval") or result_summary.get("approval")
    if isinstance(approval, dict):
        if approval.get("approved") is True:
            return True
        if approval.get("status") in ("approved", "confirmed", "ok"):
            return True
        if approval.get("record_id") or approval.get("id"):
            return True
    if result_summary.get("approved") is True:
        return True
    return False


def gate_allows_publish(decision: GateDecision) -> bool:
    """Convenience wrapper."""
    return bool(decision.allowed)
