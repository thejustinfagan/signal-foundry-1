"""Phase 3 improvement controller: dedupe, promotion floors, registry, calibration."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.foundry.db import close_db, ensure_db_ready, reset_db_state
from src.foundry.improve.calibration import (
    build_calibration_report,
    expected_calibration_error,
    record_sample,
    reliability_bins,
    suggest_threshold_delta,
)
from src.foundry.improve.eval_runner import (
    build_smoke_report,
    count_eval_cases,
    normalize_task_report,
    run_all_tasks,
    unified_report_schema,
)
from src.foundry.improve.failure_collector import (
    failure_signature_hash,
    propose_eval_case,
)
from src.foundry.improve.prompt_registry import (
    get_active_version,
    resolve_prompt_text_sync,
    set_active_version,
)
from src.foundry.improve.promotion import (
    confirm_promotion,
    evaluate_promotion_floors,
    propose_promotion,
)
from src.foundry.improve.reward import compute_reward, reward_from_job
from src.foundry.metrics_export import get_foundry_metrics


@pytest.fixture
async def foundry_tmp(tmp_path, monkeypatch):
    db_path = tmp_path / "foundry.db"
    pack_dir = tmp_path / "packs"
    pack_dir.mkdir()
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    url = f"sqlite+aiosqlite:///{db_path}"

    await close_db()
    reset_db_state()
    get_foundry_metrics().reset()

    import src.config as config_mod

    config_mod._settings = None
    from src.config import Settings

    settings = Settings(
        database_url=url,
        evidence_pack_dir=str(pack_dir),
        foundry_enable_jobs=True,
    )
    monkeypatch.setattr(config_mod, "_settings", settings)
    monkeypatch.setattr(config_mod, "get_settings", lambda: settings)

    await ensure_db_ready(url)
    yield {"db": url, "packs": pack_dir, "inbox": inbox, "tmp": tmp_path}

    await close_db()
    reset_db_state()
    config_mod._settings = None
    get_foundry_metrics().reset()


class TestReward:
    def test_success_cheap_high(self):
        s = compute_reward(success=True, cost_usd=0.0, latency_ms=0.0)
        assert s == 1.0

    def test_failure_penalized(self):
        s = compute_reward(success=False, cost_usd=0.1, latency_ms=1000)
        assert s < 0

    def test_cost_penalty(self):
        cheap = compute_reward(success=True, cost_usd=0.01, latency_ms=100)
        expensive = compute_reward(success=True, cost_usd=1.0, latency_ms=100)
        assert cheap > expensive

    def test_reward_from_job_partial(self):
        r = reward_from_job({"status": "partial", "cost_usd": 0.0, "latency_ms": 0})
        assert 0.4 <= r <= 0.6


class TestFailureDedupe:
    def test_signature_stable(self):
        a = failure_signature_hash(
            task="task2_browser",
            failure_type="not_found",
            failure_modes=["element_missing"],
            error_text="Cannot find price on page",
        )
        b = failure_signature_hash(
            task="task2_browser",
            failure_type="not_found",
            failure_modes=["element_missing"],
            error_text="Cannot find price on page",
        )
        assert a == b
        assert len(a) == 64

    def test_signature_ignores_uuids(self):
        a = failure_signature_hash(
            task="task3_sec",
            failure_type="parse",
            error_text="trace 123e4567-e89b-12d3-a456-426614174000 failed",
        )
        b = failure_signature_hash(
            task="task3_sec",
            failure_type="parse",
            error_text="trace 999e4567-e89b-12d3-a456-426614174999 failed",
        )
        assert a == b

    @pytest.mark.asyncio
    async def test_propose_dedupes(self, foundry_tmp):
        inbox = foundry_tmp["inbox"]
        r1 = await propose_eval_case(
            task="task2_browser",
            failure_type="blocked",
            failure_modes=["authwall"],
            error_text="hit /authwall",
            input_payload={"url": "https://example.com"},
            inbox_dir=inbox,
            job_id="j1",
        )
        assert r1["created"] is True
        assert r1["inbox_path"]
        assert Path(r1["inbox_path"]).is_file()

        r2 = await propose_eval_case(
            task="task2_browser",
            failure_type="blocked",
            failure_modes=["authwall"],
            error_text="hit /authwall",
            input_payload={"url": "https://example.com"},
            inbox_dir=inbox,
            job_id="j2",
        )
        assert r2["created"] is False
        assert r2["count"] == 2
        assert r2["signature_hash"] == r1["signature_hash"]
        # Still only one proposal file for this signature
        files = list(inbox.glob("*.json"))
        assert len(files) == 1


class TestPromotionFloors:
    def _report(self, sr: float, cost: float, tag_pass: bool = True) -> dict:
        cases = []
        for i in range(10):
            tags = ["edge_case"] if i < 3 else []
            if i < 2:
                tags.append("grounding")
            passed = tag_pass if tags else (i / 10 < sr)
            # ensure overall rate roughly matches
            cases.append(
                {
                    "case_id": str(i),
                    "passed": passed,
                    "success": passed,
                    "tags": tags,
                    "cost_usd": cost,
                    "latency_ms": 100,
                }
            )
        # Force overall success_rate via schema field
        return unified_report_schema(
            task="task2_browser",
            success_rate=sr,
            case_count=10,
            passed_count=int(sr * 10),
            avg_cost_usd=cost,
            cases=cases,
        )

    def test_blocks_success_regression(self):
        active = self._report(0.95, 0.01)
        candidate = self._report(0.80, 0.01)
        floors = evaluate_promotion_floors(active, candidate, epsilon=0.02)
        assert floors["allowed"] is False
        assert any("success_rate regression" in r for r in floors["reasons"])

    def test_blocks_cost_blowup(self):
        active = self._report(0.90, 0.10)
        candidate = self._report(0.90, 0.50)  # 5x cost
        floors = evaluate_promotion_floors(active, candidate, cost_slack=0.15)
        assert floors["allowed"] is False
        assert any("cost over budget" in r for r in floors["reasons"])

    def test_allows_equal_or_better(self):
        active = self._report(0.90, 0.10)
        candidate = self._report(0.92, 0.09)
        floors = evaluate_promotion_floors(active, candidate)
        assert floors["allowed"] is True

    def test_blocks_critical_tag_regression(self):
        active = unified_report_schema(
            task="t",
            success_rate=0.9,
            case_count=2,
            passed_count=2,
            avg_cost_usd=0.01,
            cases=[
                {"case_id": "a", "passed": True, "tags": ["edge_case"], "cost_usd": 0.01},
                {"case_id": "b", "passed": True, "tags": ["grounding"], "cost_usd": 0.01},
            ],
        )
        candidate = unified_report_schema(
            task="t",
            success_rate=0.9,
            case_count=2,
            passed_count=2,
            avg_cost_usd=0.01,
            cases=[
                {"case_id": "a", "passed": False, "tags": ["edge_case"], "cost_usd": 0.01},
                {"case_id": "b", "passed": True, "tags": ["grounding"], "cost_usd": 0.01},
            ],
        )
        # Override success_rate so overall passes but tag fails
        active["success_rate"] = 1.0
        candidate["success_rate"] = 1.0
        floors = evaluate_promotion_floors(active, candidate)
        assert floors["allowed"] is False
        assert any("edge_case" in r for r in floors["reasons"])

    @pytest.mark.asyncio
    async def test_confirm_requires_hitl(self, foundry_tmp, tmp_path):
        active = self._report(0.90, 0.05)
        candidate = self._report(0.95, 0.04)
        ap = tmp_path / "active.json"
        cp = tmp_path / "cand.json"
        ap.write_text(json.dumps(active))
        cp.write_text(json.dumps(candidate))

        rejected = await confirm_promotion(
            task="task2_browser",
            stem="planner",
            from_version="v2",
            to_version="v3",
            active_report_path=str(ap),
            candidate_report_path=str(cp),
            confirmed_by="tester",
            confirm=False,
        )
        assert rejected["status"] == "rejected"

        bad = self._report(0.50, 0.04)
        bp = tmp_path / "bad.json"
        bp.write_text(json.dumps(bad))
        blocked = await confirm_promotion(
            task="task2_browser",
            stem="planner",
            from_version="v2",
            to_version="v3",
            active_report_path=str(ap),
            candidate_report_path=str(bp),
            confirmed_by="tester",
            confirm=True,
        )
        assert blocked["status"] == "blocked"

        ok = await confirm_promotion(
            task="task2_browser",
            stem="planner",
            from_version="v2",
            to_version="v3",
            active_report_path=str(ap),
            candidate_report_path=str(cp),
            confirmed_by="tester",
            confirm=True,
        )
        assert ok["status"] == "promoted"
        assert ok["reversible"] is True
        active_row = await get_active_version("task2_browser", "planner")
        assert active_row is not None
        assert active_row["version"] == "v3"


class TestRegistry:
    def test_resolve_sync_task3_boundary(self):
        text, ver = resolve_prompt_text_sync(
            "task3_sec",
            "boundary_refine",
            fallback_versions=("v4", "v3", "v2", "v1"),
        )
        assert text
        assert ver == "v4"

    def test_resolve_sync_task2_planner(self):
        text, ver = resolve_prompt_text_sync(
            "task2_browser",
            "planner",
            fallback_versions=("v3", "v2", "v1"),
        )
        assert text
        assert ver in ("v3", "v2", "v1")

    @pytest.mark.asyncio
    async def test_set_active(self, foundry_tmp):
        row = await set_active_version("task3_sec", "boundary_refine", "v4")
        assert row["is_active"] is True
        assert row["version"] == "v4"
        got = await get_active_version("task3_sec", "boundary_refine")
        assert got["version"] == "v4"


class TestCalibration:
    def test_ece_perfect(self):
        samples = [
            {"confidence": 0.9, "outcome_success": True},
            {"confidence": 0.9, "outcome_success": True},
            {"confidence": 0.1, "outcome_success": False},
            {"confidence": 0.1, "outcome_success": False},
        ]
        ece = expected_calibration_error(samples, n_bins=10)
        assert ece < 0.2

    def test_bins_structure(self):
        samples = [{"confidence": i / 10, "outcome_success": i > 5} for i in range(11)]
        bins = reliability_bins(samples, n_bins=5)
        assert len(bins) == 5
        assert sum(b["count"] for b in bins) == len(samples)

    def test_suggest_no_auto_apply(self):
        samples = [{"confidence": 0.6, "outcome_success": False} for _ in range(20)]
        s = suggest_threshold_delta(samples, current_threshold=0.55)
        assert s["auto_apply"] is False

    @pytest.mark.asyncio
    async def test_record_and_report(self, foundry_tmp, tmp_path):
        for i in range(20):
            await record_sample(
                task="task3_sec",
                confidence=0.1 * (i % 10),
                outcome_success=i % 3 != 0,
                trace_id=f"t{i}",
            )
        report = await build_calibration_report(
            task="task3_sec",
            write=True,
            report_dir=tmp_path / "cal",
        )
        assert report["sample_count"] == 20
        assert "ece" in report
        assert report["auto_apply"] is False
        assert Path(report["report_path"]).is_file()


class TestEvalRunner:
    def test_eval_case_counts_not_reduced(self):
        counts = count_eval_cases()
        assert counts.get("task1", 0) >= 8
        assert counts.get("task2", 0) >= 46
        assert counts.get("task3", 0) >= 37

    def test_smoke_report(self):
        r = build_smoke_report("task2_browser")
        assert r["schema"] == "foundry.eval_report.v1"
        assert r["case_count"] >= 46
        assert r["success_rate"] == 1.0

    def test_normalize_legacy(self):
        raw = {
            "summary": {"success_rate": 0.75, "avg_cost_usd": 0.02},
            "results": [
                {"id": "1", "passed": True, "cost_usd": 0.01},
                {"id": "2", "passed": False, "cost_usd": 0.03},
                {"id": "3", "passed": True, "cost_usd": 0.02},
                {"id": "4", "score": 1.0, "cost_usd": 0.02},
            ],
        }
        n = normalize_task_report(raw, "task1_cicd")
        assert n["schema"] == "foundry.eval_report.v1"
        assert n["case_count"] == 4
        assert n["passed_count"] == 3

    @pytest.mark.asyncio
    async def test_run_all_tasks_smoke(self, foundry_tmp, tmp_path):
        bundle = await run_all_tasks(mode="smoke", results_dir=tmp_path / "results")
        assert bundle["schema"] == "foundry.eval_bundle.v1"
        assert len(bundle["reports"]) == 3
        assert bundle["guards"]["task1_ok"]
        assert bundle["guards"]["task2_ok"]
        assert bundle["guards"]["task3_ok"]
        assert Path(bundle["bundle_path"]).is_file()


class TestProposeApiShape:
    @pytest.mark.asyncio
    async def test_propose_promotion_status(self, foundry_tmp, tmp_path):
        active = unified_report_schema(
            task="t", success_rate=0.9, case_count=1, passed_count=1, avg_cost_usd=0.1,
            cases=[{"case_id": "1", "passed": True, "cost_usd": 0.1}],
        )
        cand = unified_report_schema(
            task="t", success_rate=0.95, case_count=1, passed_count=1, avg_cost_usd=0.05,
            cases=[{"case_id": "1", "passed": True, "cost_usd": 0.05}],
        )
        ap = tmp_path / "a.json"
        cp = tmp_path / "c.json"
        ap.write_text(json.dumps(active))
        cp.write_text(json.dumps(cand))
        prop = await propose_promotion(
            task="task1_cicd",
            stem="skill_match",
            from_version="v1",
            to_version="v1",
            active_report_path=str(ap),
            candidate_report_path=str(cp),
        )
        assert prop["requires_human_confirm"] is True
        assert prop["auto_promote"] is False
        assert prop["status"] == "proposed"
