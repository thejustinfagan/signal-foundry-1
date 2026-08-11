"""
Progressive Improvement Controller (Phase 3).

Nightly / on-demand evals, failure → evals/_inbox proposals, prompt registry
with HITL promotion, confidence calibration, and cost/quality reward signals.

Auto-promotion without human confirmation is **off by default** and stays off
unless explicitly enabled in a future phase.
"""

from __future__ import annotations

from src.foundry.improve.reward import compute_reward
from src.foundry.improve.failure_collector import failure_signature_hash, propose_eval_case

__all__ = [
    "compute_reward",
    "failure_signature_hash",
    "propose_eval_case",
]
