"""
Prometheus text exposition for Foundry.

Keeps existing JSON ``/metrics`` (cost tracker) untouched — serve Prometheus
on ``/metrics/prometheus``.
"""

from __future__ import annotations

from typing import Any, Optional

from src.foundry.metrics_export import get_foundry_metrics
from src.shared.logger import get_logger

logger = get_logger("foundry.prometheus")

_PROM_AVAILABLE: Optional[bool] = None
_counters: dict[str, Any] = {}
_gauges: dict[str, Any] = {}


def _try_import_prometheus() -> bool:
    global _PROM_AVAILABLE
    if _PROM_AVAILABLE is not None:
        return _PROM_AVAILABLE
    try:
        from prometheus_client import Counter, Gauge, REGISTRY  # noqa: F401

        _PROM_AVAILABLE = True
    except ImportError:
        _PROM_AVAILABLE = False
    return _PROM_AVAILABLE


def _ensure_instruments() -> None:
    if not _try_import_prometheus():
        return
    if _gauges:
        return
    from prometheus_client import Gauge

    # Gauges only (process snapshots) — avoids Counter/_total name collisions
    for key, help_text in (
        ("foundry_jobs_created", "Jobs created (process snapshot)"),
        ("foundry_jobs_completed", "Jobs completed (process snapshot)"),
        ("foundry_jobs_failed", "Jobs failed (process snapshot)"),
        ("foundry_packs_written", "Packs written (process snapshot)"),
        ("foundry_budget_stops", "Budget stops (process snapshot)"),
        ("foundry_jobs_idempotent_hits", "Idempotent create hits"),
        ("foundry_total_cost_usd", "Cumulative tracked cost USD (process)"),
    ):
        _gauges[key] = Gauge(key, help_text)


def sync_from_foundry_metrics() -> None:
    """Pull snapshot from in-memory FoundryMetrics into Prometheus gauges."""
    if not _try_import_prometheus():
        return
    _ensure_instruments()
    snap = get_foundry_metrics().snapshot()
    mapping = {
        "foundry_jobs_created": "jobs_created",
        "foundry_jobs_completed": "jobs_completed",
        "foundry_jobs_failed": "jobs_failed",
        "foundry_packs_written": "packs_written",
        "foundry_budget_stops": "budget_stops",
        "foundry_jobs_idempotent_hits": "jobs_idempotent_hits",
        "foundry_total_cost_usd": "total_cost_usd",
    }
    for gauge_name, snap_key in mapping.items():
        _gauges[gauge_name].set(float(snap.get(snap_key) or 0))


def render_prometheus_text() -> str:
    """Return Prometheus text format (or a minimal text fallback)."""
    if _try_import_prometheus():
        from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

        sync_from_foundry_metrics()
        return generate_latest().decode("utf-8"), CONTENT_TYPE_LATEST

    # Fallback without prometheus-client
    snap = get_foundry_metrics().snapshot()
    lines = [
        "# HELP foundry_jobs_created Jobs created",
        "# TYPE foundry_jobs_created gauge",
        f"foundry_jobs_created {snap.get('jobs_created', 0)}",
        "# HELP foundry_jobs_completed Jobs completed",
        "# TYPE foundry_jobs_completed gauge",
        f"foundry_jobs_completed {snap.get('jobs_completed', 0)}",
        "# HELP foundry_jobs_failed Jobs failed",
        "# TYPE foundry_jobs_failed gauge",
        f"foundry_jobs_failed {snap.get('jobs_failed', 0)}",
        "# HELP foundry_packs_written Packs written",
        "# TYPE foundry_packs_written gauge",
        f"foundry_packs_written {snap.get('packs_written', 0)}",
        "# HELP foundry_total_cost_usd Total cost USD",
        "# TYPE foundry_total_cost_usd gauge",
        f"foundry_total_cost_usd {snap.get('total_cost_usd', 0)}",
        "# HELP foundry_budget_stops Budget stops",
        "# TYPE foundry_budget_stops gauge",
        f"foundry_budget_stops {snap.get('budget_stops', 0)}",
        "",
    ]
    return "\n".join(lines), "text/plain; version=0.0.4; charset=utf-8"
