"""
Unified budget guard wrapping CostTracker + global Settings ceiling.

Optional org daily budget kill-switch (FOUNDRY_DAILY_BUDGET_USD) when > 0.
"""

from __future__ import annotations

from typing import Optional

from src.shared.cost_tracker import (
    DEFAULT_BUDGET_CAP_USD,
    BudgetExceededError,
    CostTracker,
    get_cost_tracker,
)
from src.shared.logger import get_logger

logger = get_logger("foundry.budgets")


def resolve_budget_cap(
    task: str = "",
    cap_usd: Optional[float] = None,
    *,
    apply_global: bool = True,
) -> float:
    """Resolve effective USD budget cap for a request.

    Priority:
      1. Explicit ``cap_usd`` when > 0
      2. Per-task default from ``DEFAULT_BUDGET_CAP_USD``
      3. Global ``Settings.max_cost_per_request_usd`` as an upper bound when
         ``apply_global`` is True (never raises the per-task cap; only clamps down)
    """
    if cap_usd is not None and cap_usd > 0:
        effective = float(cap_usd)
    else:
        effective = float(DEFAULT_BUDGET_CAP_USD.get(task, 0.50))

    if apply_global:
        try:
            from src.config import get_settings

            global_cap = float(get_settings().max_cost_per_request_usd or 0.0)
        except Exception:
            global_cap = 0.0
        if global_cap > 0:
            effective = min(effective, global_cap)

    return effective


def check_budget(
    trace_id: str,
    *,
    task: str = "",
    cap_usd: Optional[float] = None,
    tracker: Optional[CostTracker] = None,
    apply_global: bool = True,
) -> None:
    """Raise ``BudgetExceededError`` when cost so far exceeds the effective cap.

    Wraps ``CostTracker.check_request_budget`` after resolving the global
    ceiling from Settings. No-op when the resolved cap is <= 0.
    """
    tracker = tracker or get_cost_tracker()
    # Optional org daily kill-switch (FOUNDRY_DAILY_BUDGET_USD > 0)
    try:
        from src.config import get_settings

        daily = float(getattr(get_settings(), "foundry_daily_budget_usd", 0.0) or 0.0)
        if daily > 0:
            from src.foundry.metrics_export import get_foundry_metrics

            spent = float(get_foundry_metrics().snapshot().get("total_cost_usd") or 0.0)
            if spent >= daily:
                logger.warning(
                    "daily_budget_kill_switch",
                    spent_usd=spent,
                    daily_cap=daily,
                    trace_id=trace_id,
                )
                raise BudgetExceededError(
                    trace_id=trace_id,
                    cost_so_far=spent,
                    cap_usd=daily,
                    task=task or "daily",
                )
    except BudgetExceededError:
        raise
    except Exception:
        pass

    effective = resolve_budget_cap(task=task, cap_usd=cap_usd, apply_global=apply_global)
    tracker.check_request_budget(trace_id, cap_usd=effective, task=task)


def budget_ok(
    trace_id: str,
    *,
    task: str = "",
    cap_usd: Optional[float] = None,
    tracker: Optional[CostTracker] = None,
    apply_global: bool = True,
) -> bool:
    """Return True if still under budget; False if exceeded (does not raise)."""
    try:
        check_budget(
            trace_id,
            task=task,
            cap_usd=cap_usd,
            tracker=tracker,
            apply_global=apply_global,
        )
        return True
    except BudgetExceededError:
        try:
            from src.foundry.metrics_export import get_foundry_metrics

            get_foundry_metrics().inc_budget_stops()
        except Exception:
            pass
        return False
