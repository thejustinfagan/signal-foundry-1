"""Publish gate policy tests."""

from __future__ import annotations

from src.foundry.gates import evaluate_publish_gate
from src.foundry.schemas import JobRecord, JobStatus


def test_gate_allows_success_under_budget():
    d = evaluate_publish_gate(
        task="task3_sec",
        status="success",
        cost_usd=0.01,
        budget_cap=2.0,
        content_hash="abc",
        already_published=False,
        input_payload={},
        result_summary={"confidence": 0.9},
    )
    assert d.allowed is True


def test_gate_blocks_failed_status():
    d = evaluate_publish_gate(task="task1_cicd", status="failed", cost_usd=0.0)
    assert d.allowed is False
    assert any("status_not_publishable" in r for r in d.reasons)


def test_gate_blocks_cost_over_budget():
    d = evaluate_publish_gate(
        task="task2_browser",
        status="success",
        cost_usd=5.0,
        budget_cap=1.0,
    )
    assert d.allowed is False
    assert any("cost_exceeds_budget" in r for r in d.reasons)


def test_gate_blocks_already_published():
    d = evaluate_publish_gate(
        task="task3_sec",
        status="success",
        content_hash="deadbeef",
        already_published=True,
    )
    assert d.allowed is False
    assert any("already_published" in r for r in d.reasons)


def test_gate_blocks_task1_write_without_approval():
    d = evaluate_publish_gate(
        task="task1_cicd",
        status="success",
        cost_usd=0.0,
        input_payload={"skill_name": "build-and-release", "dry_run": False},
        result_summary={},
    )
    assert d.allowed is False
    assert any("dry_run_or_approval" in r for r in d.reasons)


def test_gate_allows_task1_write_with_approval():
    d = evaluate_publish_gate(
        task="task1_cicd",
        status="success",
        cost_usd=0.0,
        input_payload={
            "skill_name": "build-and-release",
            "dry_run": False,
            "approved": True,
        },
    )
    assert d.allowed is True


def test_gate_allows_task1_write_dry_run():
    d = evaluate_publish_gate(
        task="task1_cicd",
        status="success",
        input_payload={"skill_name": "build-and-release", "dry_run": True},
    )
    assert d.allowed is True


def test_gate_blocks_task2_unverified():
    d = evaluate_publish_gate(
        task="task2_browser",
        status="partial",
        result_summary={"status": "unverified", "failure_modes": ["unverified"]},
        block_unverified_task2=True,
    )
    assert d.allowed is False
    assert any("unverified" in r for r in d.reasons)


def test_gate_from_job_record():
    job = JobRecord(
        job_id="j1",
        task="task3_sec",
        status=JobStatus.SUCCESS,
        cost_usd=0.1,
        result_summary={"ok": True},
    )
    d = evaluate_publish_gate(job=job, budget_cap=1.0)
    assert d.allowed is True
    assert d.job_id == "j1"
