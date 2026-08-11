"""Deterministic triage classifier tests."""

from __future__ import annotations

from src.foundry.schemas import FoundryEvent
from src.foundry.triage import CostTier, TriageAction, triage_event, triage_job


def test_drop_github_ping():
    d = triage_event(FoundryEvent(event_type="github.ping", source="github_webhook", payload={}))
    assert d.action == TriageAction.DROP
    assert d.cost_tier == CostTier.FREE


def test_route_github_push_to_task1():
    d = triage_event(
        FoundryEvent(
            event_type="github.push",
            source="github_webhook",
            payload={
                "task": "task1_cicd",
                "repo_url": "https://github.com/o/r",
                "skill_name": "lint-and-test",
                "dry_run": True,
            },
        )
    )
    assert d.should_process
    assert d.task == "task1_cicd"
    assert d.cost_tier == CostTier.LOW


def test_route_sec_payload():
    d = triage_event(
        FoundryEvent(
            event_type="job.create",
            source="api",
            payload={"cik": "0000320193", "skip_llm": True},
        )
    )
    assert d.task == "task3_sec"
    assert d.cost_tier == CostTier.LOW


def test_route_browser_payload():
    d = triage_event(
        {
            "event_type": "job.create",
            "payload": {
                "task_description": "Get the title of the page",
                "target_url": "https://example.com",
            },
        }
    )
    assert d.task == "task2_browser"
    assert d.cost_tier == CostTier.HIGH


def test_noise_flag_drops():
    d = triage_event(FoundryEvent(event_type="job.create", payload={"task": "task3_sec", "_noise": True}))
    assert d.action == TriageAction.DROP


def test_triage_job_override():
    d = triage_job("task1_cicd", {"skill_name": "security-scan", "dry_run": True})
    assert d.should_process
    assert d.task == "task1_cicd"


def test_explicit_task_alias():
    d = triage_event(FoundryEvent(event_type="x", payload={"task": "t3", "cik": "1"}))
    assert d.task == "task3_sec"
