"""
Simple in-memory counters for Foundry jobs/cost/failures.

Phase 2+ may export Prometheus text; keep this module free of heavy deps.
"""

from __future__ import annotations

import threading
from typing import Any


class FoundryMetrics:
    """Thread-safe counter bag for jobs, cost, and failures."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.jobs_created: int = 0
        self.jobs_completed: int = 0
        self.jobs_failed: int = 0
        self.jobs_idempotent_hits: int = 0
        self.packs_written: int = 0
        self.total_cost_usd: float = 0.0
        self.budget_stops: int = 0

    def inc_jobs_created(self, *, idempotent: bool = False) -> None:
        with self._lock:
            if idempotent:
                self.jobs_idempotent_hits += 1
            else:
                self.jobs_created += 1

    def inc_jobs_completed(self, cost_usd: float = 0.0) -> None:
        with self._lock:
            self.jobs_completed += 1
            self.total_cost_usd += float(cost_usd or 0.0)

    def inc_jobs_failed(self) -> None:
        with self._lock:
            self.jobs_failed += 1

    def inc_packs_written(self) -> None:
        with self._lock:
            self.packs_written += 1

    def inc_budget_stops(self) -> None:
        with self._lock:
            self.budget_stops += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "jobs_created": self.jobs_created,
                "jobs_completed": self.jobs_completed,
                "jobs_failed": self.jobs_failed,
                "jobs_idempotent_hits": self.jobs_idempotent_hits,
                "packs_written": self.packs_written,
                "total_cost_usd": round(self.total_cost_usd, 6),
                "budget_stops": self.budget_stops,
            }

    def reset(self) -> None:
        """Clear counters (tests)."""
        with self._lock:
            self.jobs_created = 0
            self.jobs_completed = 0
            self.jobs_failed = 0
            self.jobs_idempotent_hits = 0
            self.packs_written = 0
            self.total_cost_usd = 0.0
            self.budget_stops = 0


_metrics: FoundryMetrics | None = None


def get_foundry_metrics() -> FoundryMetrics:
    """Singleton metrics bag."""
    global _metrics
    if _metrics is None:
        _metrics = FoundryMetrics()
    return _metrics
