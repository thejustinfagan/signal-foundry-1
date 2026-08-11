"""E2E worker with mocked engines (no live LLM/GitHub/SEC)."""

from __future__ import annotations

import pytest

from src.foundry.db import close_db, ensure_db_ready, reset_db_state
from src.foundry.jobs import create_job, get_job, list_jobs
from src.foundry.metrics_export import get_foundry_metrics
from src.foundry.orchestrator import Orchestrator, OrchestratorResult, set_orchestrator
from src.foundry.schemas import JobStatus
from src.worker import process_one_job


@pytest.fixture
async def foundry_tmp(tmp_path, monkeypatch):
    db_path = tmp_path / "foundry.db"
    pack_dir = tmp_path / "packs"
    pack_dir.mkdir()
    pub_dir = tmp_path / "published"
    pub_dir.mkdir()
    url = f"sqlite+aiosqlite:///{db_path}"

    await close_db()
    reset_db_state()
    get_foundry_metrics().reset()
    set_orchestrator(None)

    import src.config as config_mod

    config_mod._settings = None
    from src.config import Settings

    settings = Settings(
        database_url=url,
        evidence_pack_dir=str(pack_dir),
        foundry_enable_jobs=True,
        foundry_publish_dir=str(pub_dir),
        max_cost_per_request_usd=2.0,
    )
    monkeypatch.setattr(config_mod, "_settings", settings)
    monkeypatch.setattr(config_mod, "get_settings", lambda: settings)

    await ensure_db_ready(url)
    yield {"db": url, "packs": pack_dir, "pub": pub_dir, "settings": settings}

    set_orchestrator(None)
    await close_db()
    reset_db_state()
    config_mod._settings = None
    get_foundry_metrics().reset()


async def _mock_t3(payload, *, trace_id: str = ""):
    return OrchestratorResult(
        status="success",
        result_summary={
            "cik": payload.get("cik"),
            "items_found": 12,
            "status": "success",
            "overall_confidence": 0.9,
        },
        cost_usd=0.02,
        latency_ms=12.0,
        confidence=0.9,
        stages_used=["rule_parse", "validate"],
    )


async def _mock_t1_release(payload, *, trace_id: str = ""):
    return OrchestratorResult(
        status="success",
        result_summary={
            "skill_name": payload.get("skill_name"),
            "dry_run": payload.get("dry_run"),
            "status": "success",
        },
        cost_usd=0.0,
        latency_ms=5.0,
    )


@pytest.mark.asyncio
async def test_worker_processes_job_e2e(foundry_tmp):
    orch = Orchestrator(task3_runner=_mock_t3)
    job, created = await create_job(
        task="task3_sec",
        input_payload={"cik": "0000320193", "skip_llm": True},
        pipeline_version="sec-extract-1",
        trace_id="tr-worker-1",
    )
    assert created
    assert job.status == JobStatus.PENDING

    summary = await process_one_job(worker_id="test-worker", orchestrator=orch, publish=True)
    assert summary is not None
    assert summary["status"] == "success"
    assert summary["pack_id"]
    assert summary["gate_allowed"] is True
    assert summary["outbox_ids"]

    updated = await get_job(job.job_id)
    assert updated is not None
    assert updated.status == JobStatus.SUCCESS
    assert updated.pack_id == summary["pack_id"]
    assert updated.cost_usd == pytest.approx(0.02)

    # Idle second call
    assert await process_one_job(worker_id="test-worker", orchestrator=orch) is None


@pytest.mark.asyncio
async def test_worker_gate_blocks_write_without_approval(foundry_tmp):
    orch = Orchestrator(task1_runner=_mock_t1_release)
    job, _ = await create_job(
        task="task1_cicd",
        input_payload={
            "skill_name": "build-and-release",
            "repo_url": "https://github.com/acme/demo",
            "dry_run": False,
        },
        pipeline_version="cicd-skill-1",
    )
    summary = await process_one_job(worker_id="w", orchestrator=orch, publish=True)
    assert summary is not None
    assert summary["status"] == "success"
    assert summary["gate_allowed"] is False
    assert any("dry_run_or_approval" in r for r in summary["gate_reasons"])
    assert summary["outbox_ids"] == []

    updated = await get_job(job.job_id)
    assert updated.status == JobStatus.SUCCESS  # work completed; publish blocked


@pytest.mark.asyncio
async def test_worker_triage_drop(foundry_tmp):
    orch = Orchestrator(task3_runner=_mock_t3)
    job, _ = await create_job(
        task="task3_sec",
        input_payload={"cik": "1", "_noise": True},
        pipeline_version="sec-extract-1",
    )
    summary = await process_one_job(worker_id="w", orchestrator=orch)
    assert summary is not None
    assert summary.get("skipped") is True
    updated = await get_job(job.job_id)
    assert updated.status == JobStatus.CANCELLED


@pytest.mark.asyncio
async def test_claim_and_list(foundry_tmp):
    await create_job(task="task3_sec", input_payload={"cik": "a"}, pipeline_version="p1")
    await create_job(task="task3_sec", input_payload={"cik": "b"}, pipeline_version="p1")
    jobs = await list_jobs(limit=10)
    assert len(jobs) == 2
