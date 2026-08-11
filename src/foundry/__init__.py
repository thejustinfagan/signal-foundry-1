"""
Foundry platform spine — durable jobs, evidence packs, workers, gates, publish.

Phase 1: persistence and job APIs (sync task engines remain default).
Phase 2: event bus, worker, triage, publish gates, outbox, CLI, GitHub webhooks.

Task engines are never rewritten — orchestrator wraps T1/T2/T3.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.2.0"
