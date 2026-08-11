"""Intake adapters: external signals → FoundryEvent."""

from __future__ import annotations

from src.foundry.intake.base import IntakeAdapter, IntakeResult
from src.foundry.intake.github_webhook import GitHubWebhookIntake
from src.foundry.intake.http_manual import HttpManualIntake

__all__ = [
    "IntakeAdapter",
    "IntakeResult",
    "HttpManualIntake",
    "GitHubWebhookIntake",
]
