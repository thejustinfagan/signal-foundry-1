"""
Cost / quality reward signal for Foundry runs.

score = success - λ·cost - μ·latency_norm

Used for offline ranking and nightly reports — never auto-applies thresholds.
"""

from __future__ import annotations

from typing import Any, Optional


DEFAULT_LAMBDA = 0.5  # weight on USD cost
DEFAULT_MU = 0.1  # weight on normalized latency
DEFAULT_LATENCY_REF_MS = 60_000.0  # 60s → latency_norm ≈ 1.0


def compute_reward(
    *,
    success: bool | float,
    cost_usd: float = 0.0,
    latency_ms: float = 0.0,
    lambda_cost: float = DEFAULT_LAMBDA,
    mu_latency: float = DEFAULT_MU,
    latency_ref_ms: float = DEFAULT_LATENCY_REF_MS,
) -> float:
    """Compute a scalar reward for one run or eval case.

    Args:
        success: True/False or continuous [0, 1] success rate.
        cost_usd: Estimated USD spend for the run.
        latency_ms: End-to-end latency in milliseconds.
        lambda_cost: Penalty weight for cost (default 0.5).
        mu_latency: Penalty weight for normalized latency (default 0.1).
        latency_ref_ms: Latency that maps to norm=1.0.

    Returns:
        Higher is better. Successful cheap/fast runs score near 1.0;
        failures score ≤ 0 after penalties.
    """
    s = float(success) if not isinstance(success, bool) else (1.0 if success else 0.0)
    s = max(0.0, min(1.0, s))
    cost = max(0.0, float(cost_usd or 0.0))
    lat = max(0.0, float(latency_ms or 0.0))
    ref = max(1.0, float(latency_ref_ms or DEFAULT_LATENCY_REF_MS))
    latency_norm = min(lat / ref, 5.0)  # cap extreme outliers
    score = s - float(lambda_cost) * cost - float(mu_latency) * latency_norm
    return round(score, 6)


def reward_from_job(
    job: dict[str, Any] | Any,
    *,
    lambda_cost: float = DEFAULT_LAMBDA,
    mu_latency: float = DEFAULT_MU,
) -> float:
    """Derive reward from a job record (dict or object with attributes)."""
    if hasattr(job, "status"):
        status = job.status
        status_val = status.value if hasattr(status, "value") else str(status)
        cost = float(getattr(job, "cost_usd", 0.0) or 0.0)
        lat = float(getattr(job, "latency_ms", 0.0) or 0.0)
    else:
        status_val = str(job.get("status", "") or "")
        cost = float(job.get("cost_usd", 0.0) or 0.0)
        lat = float(job.get("latency_ms", 0.0) or 0.0)

    success = status_val.lower() in ("success", "partial", "completed")
    # Partial counts as 0.5 success for ranking
    if status_val.lower() == "partial":
        s: float = 0.5
    else:
        s = 1.0 if success else 0.0
    return compute_reward(
        success=s,
        cost_usd=cost,
        latency_ms=lat,
        lambda_cost=lambda_cost,
        mu_latency=mu_latency,
    )


def summarize_rewards(scores: list[float]) -> dict[str, Optional[float]]:
    """Aggregate reward list into mean / min / max."""
    if not scores:
        return {"count": 0, "mean": None, "min": None, "max": None}
    return {
        "count": len(scores),
        "mean": round(sum(scores) / len(scores), 6),
        "min": round(min(scores), 6),
        "max": round(max(scores), 6),
    }
