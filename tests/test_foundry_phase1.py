"""Phase 1 Foundry spine tests: jobs, packs, idempotency, budgets, /ready."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from src.foundry.budgets import budget_ok, check_budget, resolve_budget_cap
from src.foundry.db import close_db, ensure_db_ready, reset_db_state
from src.foundry.idempotency import content_hash
from src.foundry.jobs import complete_job, create_job, fail_job, get_job, get_job_by_trace
from src.foundry.metrics_export import get_foundry_metrics
from src.foundry.packs import get_pack, redact_secrets, write_evidence_pack, write_task3_pack
from src.foundry.schemas import JobStatus
from src.main import app
from src.shared.cost_tracker import BudgetExceededError, CostTracker

@pytest.fixture
async def foundry_tmp(tmp_path, monkeypatch):
    """Isolated SQLite + pack dir for each test; reset engine state."""
    db_path = tmp_path / "foundry.db"
    pack_dir = tmp_path / "packs"
    pack_dir.mkdir()
    url = f"sqlite+aiosqlite:///{db_path}"

    await close_db()
    reset_db_state()
    get_foundry_metrics().reset()

    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("EVIDENCE_PACK_DIR", str(pack_dir))
    monkeypatch.setenv("FOUNDRY_JOBS", "1")

    # Reset settings singleton so env takes effect
    import src.config as config_mod

    config_mod._settings = None
    monkeypatch.setattr(config_mod, "_settings", None)

    from src.config import Settings

    settings = Settings(
        database_url=url,
        evidence_pack_dir=str(pack_dir),
        foundry_enable_jobs=True,
    )
    monkeypatch.setattr(config_mod, "_settings", settings)
    monkeypatch.setattr(config_mod, "get_settings", lambda: settings)

    await ensure_db_ready(url)
    yield {"db": url, "packs": pack_dir, "settings": settings}

    await close_db()
    reset_db_state()
    config_mod._settings = None
    get_foundry_metrics().reset()


@pytest.fixture
async def client(foundry_tmp):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


class TestContentHash:
    def test_stable_hash(self):
        a = content_hash({"b": 1, "a": 2})
        b = content_hash({"a": 2, "b": 1})
        assert a == b
        assert len(a) == 64

    def test_different_payload_different_hash(self):
        assert content_hash({"x": 1}) != content_hash({"x": 2})


class TestRedaction:
    def test_redact_api_keys(self):
        payload = {
            "user_openrouter_key": "sk-or-v1-secret",
            "nested": {"token": "ghp_abcdefghijklmnopqrstuv"},
            "safe": "hello",
        }
        out = redact_secrets(payload)
        assert out["user_openrouter_key"] == "***REDACTED***"
        assert out["nested"]["token"] == "***REDACTED***"
        assert out["safe"] == "hello"


class TestJobLifecycle:
    async def test_create_get_complete(self, foundry_tmp):
        job, created = await create_job(
            task="task3_sec",
            input_payload={"cik": "0000320193", "accession": "1"},
            pipeline_version="sec-extract-1",
            trace_id="trace-abc",
        )
        assert created is True
        assert job.status == JobStatus.PENDING
        assert job.input_hash

        fetched = await get_job(job.job_id)
        assert fetched is not None
        assert fetched.job_id == job.job_id

        by_trace = await get_job_by_trace("trace-abc")
        assert by_trace is not None
        assert by_trace.job_id == job.job_id

        done = await complete_job(
            job.job_id,
            status=JobStatus.SUCCESS,
            result_summary={"items": 22},
            cost_usd=0.01,
            latency_ms=100.0,
        )
        assert done is not None
        assert done.status == JobStatus.SUCCESS
        assert done.result_summary["items"] == 22

    async def test_idempotent_create(self, foundry_tmp):
        payload = {"cik": "0000789019", "year": 2023}
        j1, c1 = await create_job(
            task="task3_sec",
            input_payload=payload,
            pipeline_version="sec-extract-1",
            trace_id="t1",
        )
        j2, c2 = await create_job(
            task="task3_sec",
            input_payload=payload,
            pipeline_version="sec-extract-1",
            trace_id="t2",
        )
        assert c1 is True
        assert c2 is False
        assert j1.job_id == j2.job_id
        assert j1.input_hash == j2.input_hash

    async def test_fail_job(self, foundry_tmp):
        job, _ = await create_job(
            task="task2_browser",
            input_payload={"url": "https://example.com"},
            pipeline_version="browser-1",
            trace_id="fail-trace",
        )
        failed = await fail_job(job.job_id, failure_type="timeout", failure_modes=["timeout"])
        assert failed is not None
        assert failed.status == JobStatus.FAILED
        assert failed.failure_type == "timeout"


class TestEvidencePacks:
    async def test_write_and_get_pack(self, foundry_tmp):
        meta = await write_evidence_pack(
            task="task3_sec",
            trace_id="pack-trace",
            input_payload={"cik": "0000320193", "api_key": "sk-or-v1-leak"},
            status="success",
            result={"items": 3, "token": "should-redact"},
            model_id="test-model",
            prompt_versions={"boundary_refine": "v4"},
            pipeline_version="sec-extract-1",
            stages_used=["rule_based", "validate"],
            extras={"cik": "0000320193"},
        )
        assert meta.pack_id
        assert meta.content_hash
        assert meta.pack_version == "1"
        assert "rule_based" in meta.stages_used

        # Secrets redacted in on-disk JSON
        pack_path = Path(foundry_tmp["packs"]) / "task3_sec" / f"{meta.pack_id}.json"
        assert pack_path.is_file()
        raw = pack_path.read_text(encoding="utf-8")
        assert "sk-or-v1-leak" not in raw

        found = await get_pack(meta.pack_id)
        assert found is not None
        loaded, path = found
        assert loaded.pack_id == meta.pack_id
        assert path

    async def test_write_task3_pack_from_result(self, foundry_tmp):
        from src.task3_sec.schemas import (
            ExtractedItem,
            ExtractionMethod,
            ExtractionResult,
            FilingMetadata,
            ItemStatus,
            ProcessingMetadata,
        )

        result = ExtractionResult(
            filing_metadata=FilingMetadata(
                cik="0000320193",
                company_name="Apple",
                accession_number="0000320193-23-000106",
                filing_date="2023-11-03",
                filing_url="https://www.sec.gov/example",
            ),
            items=[
                ExtractedItem(
                    part="I",
                    item_number="1",
                    item_title="Business",
                    content_text="Apple designs phones.",
                    char_range=[0, 20],
                    status=ItemStatus.EXTRACTED,
                    confidence=0.9,
                    extraction_method=ExtractionMethod.RULE_BASED,
                )
            ],
            processing_metadata=ProcessingMetadata(
                stages_used=["rule_based", "validate"],
                total_cost_usd=0.0,
                total_latency_ms=12.0,
                extracted_count=1,
                expected_count=22,
                extraction_completeness=1.0 / 22.0,
            ),
        )
        meta = await write_task3_pack(result, trace_id="t3-pack", model_id="none")
        assert meta is not None
        assert meta.task == "task3_sec"
        assert meta.pipeline_version == "sec-extract-1"
        assert "1" in meta.extras.get("item_hashes", {})


class TestBudgets:
    def test_resolve_cap_uses_task_default(self, monkeypatch):
        import src.config as config_mod

        config_mod._settings = None
        from src.config import Settings

        s = Settings(max_cost_per_request_usd=2.0)
        monkeypatch.setattr(config_mod, "_settings", s)
        cap = resolve_budget_cap(task="task2_browser")
        assert cap == 0.50  # task default < global

    def test_global_ceiling_clamps(self, monkeypatch):
        import src.config as config_mod

        from src.config import Settings

        s = Settings(max_cost_per_request_usd=0.10)
        monkeypatch.setattr(config_mod, "_settings", s)
        cap = resolve_budget_cap(task="task2_browser")
        assert cap == 0.10

    def test_check_budget_raises(self):
        tracker = CostTracker()
        tracker.record_call(
            model="openai/gpt-5.5",
            tokens_in=100_000,
            tokens_out=50_000,
            latency_ms=10,
            task="task2_browser",
            operation="plan",
            trace_id="budget-t",
        )
        with pytest.raises(BudgetExceededError):
            check_budget("budget-t", task="task2_browser", cap_usd=0.01, tracker=tracker)

    def test_budget_ok_false_on_exceed(self):
        tracker = CostTracker()
        tracker.record_call(
            model="openai/gpt-5.5",
            tokens_in=100_000,
            tokens_out=50_000,
            latency_ms=10,
            task="task2_browser",
            operation="plan",
            trace_id="budget-t2",
        )
        assert budget_ok("budget-t2", task="task2_browser", cap_usd=0.01, tracker=tracker) is False


class TestReadyAndJobAPI:
    async def test_ready_endpoint(self, client, foundry_tmp):
        response = await client.get("/ready")
        assert response.status_code == 200
        data = response.json()
        assert data["ready"] is True
        assert data["status"] == "ready"
        assert "database" in data["probes"]
        assert "pack_dir" in data["probes"]
        assert "settings" in data["probes"]

    async def test_health_still_ok(self, client, foundry_tmp):
        response = await client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

    async def test_create_and_get_job_api(self, client, foundry_tmp):
        create = await client.post(
            "/api/v1/foundry/jobs",
            json={
                "task": "task3_sec",
                "input": {"cik": "0001018724", "accession_number": "0001018724-23-000004"},
                "pipeline_version": "sec-extract-1",
                "trace_id": "api-trace-1",
            },
        )
        assert create.status_code == 200, create.text
        body = create.json()
        assert body["created"] is True
        job_id = body["job"]["job_id"]
        assert body["job"]["input_hash"]

        # Idempotent
        again = await client.post(
            "/api/v1/foundry/jobs",
            json={
                "task": "task3_sec",
                "input": {"cik": "0001018724", "accession_number": "0001018724-23-000004"},
                "pipeline_version": "sec-extract-1",
            },
        )
        assert again.status_code == 200
        assert again.json()["created"] is False
        assert again.json()["job"]["job_id"] == job_id

        got = await client.get(f"/api/v1/foundry/jobs/{job_id}")
        assert got.status_code == 200
        assert got.json()["job_id"] == job_id

        by_trace = await client.get("/api/v1/foundry/jobs/by-trace/api-trace-1")
        assert by_trace.status_code == 200
        assert by_trace.json()["job_id"] == job_id

    async def test_get_pack_api(self, client, foundry_tmp):
        meta = await write_evidence_pack(
            task="task1_cicd",
            trace_id="pack-api",
            input_payload={"skill": "lint-and-test"},
            status="success",
            result={"summary": "ok"},
            pipeline_version="cicd-skill-1",
        )
        resp = await client.get(f"/api/v1/foundry/packs/{meta.pack_id}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["pack"]["pack_id"] == meta.pack_id
        assert data["path"]

    async def test_foundry_metrics(self, client, foundry_tmp):
        await create_job(task="task1_cicd", input_payload={"x": 1}, pipeline_version="m1")
        resp = await client.get("/api/v1/foundry/metrics")
        assert resp.status_code == 200
        snap = resp.json()
        assert "jobs_created" in snap
