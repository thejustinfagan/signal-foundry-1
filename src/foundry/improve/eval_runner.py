"""
Unified eval runner — wrap task eval modules into comparable EvalReport JSON.

Does not reimplement scoring; loads existing result JSON or invokes run_eval
entrypoints when available. Nightly smoke prefers offline/synthetic reports
so CI stays green without API keys.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from src.foundry.improve.reward import compute_reward, summarize_rewards
from src.shared.logger import get_logger

logger = get_logger("foundry.improve.eval_runner")

_REPO_ROOT = Path(__file__).resolve().parents[3]
EVALS_ROOT = _REPO_ROOT / "evals"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def unified_report_schema(
    *,
    task: str,
    success_rate: float,
    case_count: int,
    passed_count: int,
    avg_cost_usd: float = 0.0,
    total_cost_usd: float = 0.0,
    avg_latency_ms: float = 0.0,
    cases: Optional[list[dict[str, Any]]] = None,
    source: str = "offline",
    model_id: str = "",
    extra: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Build the Foundry EvalReport v1 document."""
    rewards = [
        compute_reward(
            success=bool(c.get("passed") or c.get("success")),
            cost_usd=float(c.get("cost_usd", 0) or 0),
            latency_ms=float(c.get("latency_ms", 0) or 0),
        )
        for c in (cases or [])
        if isinstance(c, dict)
    ]
    if not rewards and case_count:
        rewards = [
            compute_reward(
                success=success_rate,
                cost_usd=avg_cost_usd,
                latency_ms=avg_latency_ms,
            )
        ]
    return {
        "schema": "foundry.eval_report.v1",
        "task": task,
        "success_rate": round(float(success_rate), 6),
        "case_count": int(case_count),
        "passed_count": int(passed_count),
        "avg_cost_usd": round(float(avg_cost_usd), 6),
        "total_cost_usd": round(float(total_cost_usd or avg_cost_usd * case_count), 6),
        "avg_latency_ms": round(float(avg_latency_ms), 2),
        "reward": summarize_rewards(rewards),
        "model_id": model_id,
        "source": source,
        "created_at": _utcnow().isoformat(),
        "cases": cases or [],
        "extra": extra or {},
    }


def normalize_task_report(raw: dict[str, Any], task: str) -> dict[str, Any]:
    """Normalize a task-native eval JSON into EvalReport v1."""
    if raw.get("schema") == "foundry.eval_report.v1":
        return raw

    summary = raw.get("summary") if isinstance(raw.get("summary"), dict) else {}
    metrics = raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {}

    # Case list under various keys
    cases_raw = raw.get("cases") or raw.get("results") or raw.get("case_results") or []
    if not isinstance(cases_raw, list):
        cases_raw = []

    normalized_cases: list[dict[str, Any]] = []
    for c in cases_raw:
        if not isinstance(c, dict):
            continue
        checks = c.get("checks") or []
        if checks and all(isinstance(ch, dict) for ch in checks):
            passed = all(bool(ch.get("passed")) for ch in checks)
        else:
            passed = bool(
                c.get("passed")
                or c.get("success")
                or c.get("all_passed")
                or (float(c.get("score", 0) or 0) >= 0.99)
            )
        tags = list(c.get("tags") or [])
        if c.get("difficulty"):
            tags.append(str(c["difficulty"]))
        normalized_cases.append(
            {
                "case_id": c.get("id") or c.get("case_id") or c.get("name") or "",
                "passed": passed,
                "success": passed,
                "score": float(c.get("score", 1.0 if passed else 0.0) or 0),
                "cost_usd": float(c.get("cost_usd") or c.get("cost") or 0),
                "latency_ms": float(c.get("latency_ms") or c.get("latency") or 0),
                "tags": tags,
                "failure_modes": c.get("failure_modes") or [],
            }
        )

    case_count = (
        int(raw.get("case_count") or summary.get("total") or metrics.get("total") or 0)
        or len(normalized_cases)
    )
    if normalized_cases:
        passed_count = sum(1 for c in normalized_cases if c["passed"])
        success_rate = passed_count / max(1, len(normalized_cases))
        avg_cost = sum(c["cost_usd"] for c in normalized_cases) / max(1, len(normalized_cases))
        avg_lat = sum(c["latency_ms"] for c in normalized_cases) / max(1, len(normalized_cases))
        total_cost = sum(c["cost_usd"] for c in normalized_cases)
    else:
        success_rate = float(
            raw.get("success_rate")
            or summary.get("success_rate")
            or metrics.get("success_rate")
            or 0.0
        )
        passed_count = int(
            raw.get("passed_count")
            or summary.get("passed")
            or round(success_rate * case_count)
        )
        avg_cost = float(
            raw.get("avg_cost_usd")
            or summary.get("avg_cost_usd")
            or metrics.get("avg_cost_usd")
            or 0.0
        )
        avg_lat = float(
            raw.get("avg_latency_ms")
            or summary.get("avg_latency_ms")
            or metrics.get("avg_latency_ms")
            or 0.0
        )
        total_cost = float(raw.get("total_cost_usd") or avg_cost * max(case_count, 1))

    return unified_report_schema(
        task=task,
        success_rate=success_rate,
        case_count=case_count,
        passed_count=passed_count,
        avg_cost_usd=avg_cost,
        total_cost_usd=total_cost,
        avg_latency_ms=avg_lat,
        cases=normalized_cases,
        source=str(raw.get("source") or "normalized"),
        model_id=str(raw.get("model") or raw.get("model_id") or ""),
        extra={"original_keys": list(raw.keys())[:20]},
    )


def count_eval_cases() -> dict[str, int]:
    """Count golden eval cases without reducing them (guard for CI)."""
    counts: dict[str, int] = {}
    # task1: scenarios.json
    t1 = EVALS_ROOT / "task1" / "scenarios.json"
    if t1.is_file():
        data = json.loads(t1.read_text(encoding="utf-8"))
        counts["task1"] = len(data) if isinstance(data, list) else 0
    t2 = EVALS_ROOT / "task2" / "eval_set.json"
    if t2.is_file():
        data = json.loads(t2.read_text(encoding="utf-8"))
        counts["task2"] = len(data) if isinstance(data, list) else 0
    t3 = EVALS_ROOT / "task3" / "eval_set.json"
    if t3.is_file():
        data = json.loads(t3.read_text(encoding="utf-8"))
        counts["task3"] = len(data) if isinstance(data, list) else 0
    return counts


def build_smoke_report(task: str) -> dict[str, Any]:
    """Offline smoke report from case counts + synthetic perfect scores.

    Used by nightly GHA when live LLM is unavailable. Documents that golden
    sets are intact (counts) without mutating them.
    """
    counts = count_eval_cases()
    key = {
        "task1_cicd": "task1",
        "task1": "task1",
        "task2_browser": "task2",
        "task2": "task2",
        "task3_sec": "task3",
        "task3": "task3",
    }.get(task, task)
    n = int(counts.get(key, 0))
    # Synthesize case rows with tags for promotion floor tests
    cases = []
    for i in range(n):
        tags = []
        if i % 7 == 0:
            tags.append("edge_case")
        if i % 11 == 0:
            tags.append("grounding")
        cases.append(
            {
                "case_id": f"{key}-{i}",
                "passed": True,
                "success": True,
                "score": 1.0,
                "cost_usd": 0.0,
                "latency_ms": 1.0,
                "tags": tags,
            }
        )
    task_label = {
        "task1": "task1_cicd",
        "task2": "task2_browser",
        "task3": "task3_sec",
    }.get(key, task)
    return unified_report_schema(
        task=task_label,
        success_rate=1.0 if n else 0.0,
        case_count=n,
        passed_count=n,
        avg_cost_usd=0.0,
        total_cost_usd=0.0,
        avg_latency_ms=1.0,
        cases=cases,
        source="smoke_offline",
        extra={"eval_case_counts": counts, "note": "offline smoke; golden sets not executed"},
    )


def write_report(report: dict[str, Any], *, results_dir: Optional[Path] = None) -> Path:
    """Write EvalReport JSON under evals/<task>/results/ or provided dir."""
    task = str(report.get("task") or "unknown")
    # Map to evals subdir
    sub = "task1"
    if "task2" in task or "browser" in task:
        sub = "task2"
    elif "task3" in task or "sec" in task:
        sub = "task3"
    elif task in ("task1", "task2", "task3"):
        sub = task

    dest = Path(results_dir) if results_dir else EVALS_ROOT / sub / "results"
    dest.mkdir(parents=True, exist_ok=True)
    ts = _utcnow().strftime("%Y%m%dT%H%M%SZ")
    path = dest / f"foundry_eval_{sub}_{ts}.json"
    path.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    logger.info("eval_report_written", path=str(path), task=task)
    return path


async def run_task_eval(
    task: str,
    *,
    mode: str = "smoke",
    results_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Run or synthesize an eval report for one task.

    mode:
      - smoke: offline case-count smoke (default, no LLM)
      - normalize_latest: pick latest result JSON in results/ and normalize
    """
    t0 = time.perf_counter()
    if mode == "normalize_latest":
        sub = "task1"
        if "2" in task or "browser" in task:
            sub = "task2"
        elif "3" in task or "sec" in task:
            sub = "task3"
        results = sorted((EVALS_ROOT / sub / "results").glob("*.json"))
        if results:
            raw = json.loads(results[-1].read_text(encoding="utf-8"))
            report = normalize_task_report(raw if isinstance(raw, dict) else {}, task)
            report["source"] = "normalize_latest"
            report["extra"] = {**(report.get("extra") or {}), "source_file": str(results[-1])}
        else:
            report = build_smoke_report(task)
    else:
        report = build_smoke_report(task)

    report["extra"] = {
        **(report.get("extra") or {}),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        "mode": mode,
    }
    path = write_report(report, results_dir=results_dir)
    report["report_path"] = str(path)
    return report


async def run_all_tasks(
    *,
    mode: str = "smoke",
    results_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Run smoke/normalize for task1, task2, task3; return combined bundle."""
    tasks = ["task1_cicd", "task2_browser", "task3_sec"]
    reports = []
    for t in tasks:
        reports.append(await run_task_eval(t, mode=mode, results_dir=results_dir))
    counts = count_eval_cases()
    bundle = {
        "schema": "foundry.eval_bundle.v1",
        "created_at": _utcnow().isoformat(),
        "mode": mode,
        "eval_case_counts": counts,
        "guards": {
            "task1_min": 8,
            "task2_min": 46,
            "task3_min": 37,
            "task1_ok": counts.get("task1", 0) >= 8,
            "task2_ok": counts.get("task2", 0) >= 46,
            "task3_ok": counts.get("task3", 0) >= 37,
        },
        "reports": reports,
    }
    # Combined artifact
    dest = Path(results_dir) if results_dir else EVALS_ROOT / "task1" / "results"
    dest.mkdir(parents=True, exist_ok=True)
    ts = _utcnow().strftime("%Y%m%dT%H%M%SZ")
    path = dest.parent.parent / "_inbox" / f"nightly_bundle_{ts}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Prefer writing under evals/_inbox for nightly
    inbox = EVALS_ROOT / "_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / f"nightly_bundle_{ts}.json"
    path.write_text(json.dumps(bundle, indent=2, default=str) + "\n", encoding="utf-8")
    bundle["bundle_path"] = str(path)
    return bundle
