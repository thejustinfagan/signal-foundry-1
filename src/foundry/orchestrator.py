"""
Thin orchestrator: map job/event → invoke existing T1/T2/T3 engines.

Does **not** reimplement skill/browser/SEC logic. Engines are injectable for tests.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from src.foundry.schemas import JobStatus
from src.shared.logger import get_logger

logger = get_logger("foundry.orchestrator")

# Engine call signature: (task, input_payload, trace_id) → EngineResult-like dict path
EngineFn = Callable[..., Awaitable[Any]]


@dataclass
class OrchestratorResult:
    """Normalized outcome from a task engine invocation."""

    status: str  # success | partial | failed
    result_summary: dict[str, Any] = field(default_factory=dict)
    raw: Any = None
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    failure_type: Optional[str] = None
    failure_modes: list[str] = field(default_factory=list)
    pack_id: Optional[str] = None
    model_id: str = ""
    stages_used: list[str] = field(default_factory=list)
    confidence: Optional[float] = None


class Orchestrator:
    """Dispatch jobs to task engines with optional dependency injection."""

    def __init__(
        self,
        *,
        task1_runner: Optional[EngineFn] = None,
        task2_runner: Optional[EngineFn] = None,
        task3_runner: Optional[EngineFn] = None,
    ) -> None:
        self._task1 = task1_runner
        self._task2 = task2_runner
        self._task3 = task3_runner

    async def execute(
        self,
        task: str,
        input_payload: dict[str, Any],
        *,
        trace_id: str = "",
        pipeline_version: str = "default",
    ) -> OrchestratorResult:
        """Invoke the appropriate engine and normalize the result."""
        start = time.monotonic()
        task_norm = (task or "").strip()
        payload = dict(input_payload or {})
        logger.info(
            "orchestrator_execute",
            task=task_norm,
            trace_id=trace_id[:12] if trace_id else "",
            pipeline_version=pipeline_version,
        )
        try:
            if task_norm == "task1_cicd":
                raw = await self._run_task1(payload, trace_id=trace_id)
                result = self._normalize_task1(raw)
            elif task_norm == "task2_browser":
                raw = await self._run_task2(payload, trace_id=trace_id)
                result = self._normalize_task2(raw)
            elif task_norm == "task3_sec":
                raw = await self._run_task3(payload, trace_id=trace_id)
                result = self._normalize_task3(raw)
            else:
                return OrchestratorResult(
                    status=JobStatus.FAILED.value,
                    failure_type="unknown_task",
                    failure_modes=["unknown_task"],
                    result_summary={"error": f"Unknown task: {task_norm}"},
                    latency_ms=(time.monotonic() - start) * 1000,
                )
        except Exception as e:
            logger.exception("orchestrator_engine_error", task=task_norm, error=str(e)[:200])
            return OrchestratorResult(
                status=JobStatus.FAILED.value,
                failure_type="engine_error",
                failure_modes=["engine_error"],
                result_summary={"error": str(e)[:500]},
                latency_ms=(time.monotonic() - start) * 1000,
            )

        if result.latency_ms <= 0:
            result.latency_ms = (time.monotonic() - start) * 1000
        return result

    async def _run_task1(self, payload: dict[str, Any], *, trace_id: str) -> Any:
        if self._task1 is not None:
            return await self._task1(payload, trace_id=trace_id)
        from src.shared.schemas import ModelSelectionRequest
        from src.task1_cicd.schemas import SkillRunRequest
        from src.task1_cicd.skill_engine import run_skill

        model_raw = payload.get("model") or {}
        if isinstance(model_raw, dict) and model_raw:
            model = ModelSelectionRequest(
                **{k: v for k, v in model_raw.items() if k in ModelSelectionRequest.model_fields}
            )
        elif payload.get("model_id") or payload.get("model_name"):
            model = ModelSelectionRequest(
                model_id=str(payload.get("model_id") or payload.get("model_name"))
            )
        else:
            model = ModelSelectionRequest()

        req = SkillRunRequest(
            skill_name=str(payload.get("skill_name") or payload.get("skill") or "lint-and-test"),
            repo_url=str(payload.get("repo_url") or payload.get("repo") or ""),
            branch=str(payload.get("branch") or "main"),
            dry_run=bool(payload["dry_run"]) if "dry_run" in payload else True,
            model=model,
        )
        return await run_skill(req, trace_id=trace_id or "foundry-worker")

    async def _run_task2(self, payload: dict[str, Any], *, trace_id: str) -> Any:
        if self._task2 is not None:
            return await self._task2(payload, trace_id=trace_id)
        from src.task2_browser.agent import BrowserAgent

        agent = BrowserAgent(
            model_name=payload.get("model_name") or payload.get("model_id"),
            user_api_key=payload.get("user_api_key") or payload.get("user_openrouter_key"),
            headless=bool(payload.get("headless", True)),
            use_vision=bool(payload.get("use_vision", False)),
        )
        return await agent.run(
            task_description=str(payload.get("task_description") or payload.get("description") or ""),
            target_url=payload.get("target_url") or payload.get("url"),
            max_steps=int(payload.get("max_steps") or 20),
            trace_id=trace_id or None,
            allow_fast_path=bool(payload.get("allow_fast_path", True)),
        )

    async def _run_task3(self, payload: dict[str, Any], *, trace_id: str) -> Any:
        if self._task3 is not None:
            return await self._task3(payload, trace_id=trace_id)
        from src.task3_sec.pipeline import extract_10k

        return await extract_10k(
            cik=payload.get("cik"),
            accession_number=payload.get("accession_number"),
            filing_url=payload.get("filing_url"),
            model_name=payload.get("model_name") or payload.get("model_id"),
            user_api_key=payload.get("user_api_key") or payload.get("user_openrouter_key"),
            skip_llm=bool(payload.get("skip_llm", False)),
            skip_xbrl=bool(payload.get("skip_xbrl", False)),
            use_vision=bool(payload.get("use_vision", False)),
            force_llm=bool(payload.get("force_llm", False)),
            max_cost_usd=payload.get("max_cost_usd"),
            trace_id=trace_id or None,
        )

    def _normalize_task1(self, raw: Any) -> OrchestratorResult:
        if isinstance(raw, OrchestratorResult):
            return raw
        if isinstance(raw, dict):
            status = str(raw.get("status") or "success").lower()
            return OrchestratorResult(
                status=_map_status(status),
                result_summary=raw,
                raw=raw,
                cost_usd=float(raw.get("cost_usd") or raw.get("total_cost_usd") or 0.0),
                latency_ms=float(raw.get("latency_ms") or 0.0),
                failure_type=raw.get("failure_type"),
                failure_modes=list(raw.get("failure_modes") or []),
                confidence=_as_float(raw.get("match_confidence") or raw.get("confidence")),
                model_id=str(raw.get("model_id") or raw.get("model") or ""),
            )
        # Pydantic ExecutionResult
        data = raw.model_dump() if hasattr(raw, "model_dump") else {}
        status = str(data.get("status") or getattr(raw, "status", "success"))
        if hasattr(status, "value"):
            status = status.value
        cost = float(data.get("total_cost_usd") or data.get("cost_usd") or getattr(raw, "total_cost_usd", 0.0) or 0.0)
        modes = data.get("failure_modes") or []
        ft = data.get("failure_type") or getattr(raw, "failure_type", None)
        if ft is not None and hasattr(ft, "value"):
            ft = ft.value
        return OrchestratorResult(
            status=_map_status(str(status)),
            result_summary=data or {"repr": repr(raw)[:500]},
            raw=raw,
            cost_usd=cost,
            latency_ms=float(data.get("latency_ms") or getattr(raw, "latency_ms", 0.0) or 0.0),
            failure_type=str(ft) if ft else None,
            failure_modes=[str(m) for m in modes] if isinstance(modes, list) else [],
            confidence=_as_float(data.get("match_confidence")),
            model_id=str(data.get("model_id") or ""),
        )

    def _normalize_task2(self, raw: Any) -> OrchestratorResult:
        if isinstance(raw, OrchestratorResult):
            return raw
        if isinstance(raw, dict):
            status = str(raw.get("status") or "success").lower()
            return OrchestratorResult(
                status=_map_status(status),
                result_summary=raw,
                raw=raw,
                cost_usd=float(raw.get("cost_usd") or raw.get("total_cost_usd") or 0.0),
                latency_ms=float(raw.get("latency_ms") or 0.0),
                failure_type=raw.get("failure_type"),
                failure_modes=list(raw.get("failure_modes") or []),
            )
        data = raw.model_dump() if hasattr(raw, "model_dump") else {}
        status = str(data.get("status") or getattr(raw, "status", "success"))
        if hasattr(status, "value"):
            status = status.value
        modes = data.get("failure_modes") or getattr(raw, "failure_modes", []) or []
        return OrchestratorResult(
            status=_map_status(str(status)),
            result_summary=data or {"repr": repr(raw)[:500]},
            raw=raw,
            cost_usd=float(data.get("total_cost_usd") or data.get("cost_usd") or 0.0),
            latency_ms=float(data.get("latency_ms") or 0.0),
            failure_type=data.get("failure_type"),
            failure_modes=[str(m) for m in modes] if isinstance(modes, list) else [],
        )

    def _normalize_task3(self, raw: Any) -> OrchestratorResult:
        if isinstance(raw, OrchestratorResult):
            return raw
        if isinstance(raw, dict):
            status = str(raw.get("status") or "success").lower()
            meta = raw.get("processing_metadata") or {}
            stages = meta.get("stages_used") if isinstance(meta, dict) else []
            return OrchestratorResult(
                status=_map_status(status),
                result_summary=raw,
                raw=raw,
                cost_usd=float(raw.get("cost_usd") or meta.get("total_cost_usd") or 0.0),
                latency_ms=float(raw.get("latency_ms") or meta.get("latency_ms") or 0.0),
                failure_type=raw.get("failure_type"),
                failure_modes=list(raw.get("failure_modes") or []),
                stages_used=list(stages or []),
                confidence=_as_float(raw.get("overall_confidence") or raw.get("confidence")),
            )
        data = raw.model_dump() if hasattr(raw, "model_dump") else {}
        meta = data.get("processing_metadata") or {}
        if hasattr(meta, "model_dump"):
            meta = meta.model_dump()
        status = str(data.get("status") or getattr(raw, "status", "success"))
        if hasattr(status, "value"):
            status = status.value
        stages = []
        if isinstance(meta, dict):
            stages = list(meta.get("stages_used") or [])
            cost = float(meta.get("total_cost_usd") or data.get("cost_usd") or 0.0)
            latency = float(meta.get("total_latency_ms") or meta.get("latency_ms") or data.get("latency_ms") or 0.0)
        else:
            cost = float(data.get("cost_usd") or 0.0)
            latency = float(data.get("latency_ms") or 0.0)
        return OrchestratorResult(
            status=_map_status(str(status)),
            result_summary=data or {"repr": repr(raw)[:500]},
            raw=raw,
            cost_usd=cost,
            latency_ms=latency,
            failure_type=data.get("failure_type"),
            failure_modes=list(data.get("failure_modes") or []),
            stages_used=stages,
            confidence=_as_float(data.get("overall_confidence")),
        )


def _map_status(status: str) -> str:
    s = (status or "").lower().strip()
    if s in ("success", "ok", "completed", "complete"):
        return JobStatus.SUCCESS.value
    if s in ("partial", "partial_success", "budget_cap"):
        return JobStatus.PARTIAL.value
    if s in ("failed", "error", "failure"):
        return JobStatus.FAILED.value
    if s in ("not_found", "unverified", "cancelled", "canceled"):
        # Treat not_found / unverified as partial for pack purposes; gates may still block publish
        if s == "cancelled" or s == "canceled":
            return JobStatus.CANCELLED.value
        return JobStatus.PARTIAL.value
    if s == "running":
        return JobStatus.RUNNING.value
    return s or JobStatus.FAILED.value


def _as_float(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# Module-level default orchestrator (real engines)
_default: Optional[Orchestrator] = None


def get_orchestrator() -> Orchestrator:
    global _default
    if _default is None:
        _default = Orchestrator()
    return _default


def set_orchestrator(orch: Optional[Orchestrator]) -> None:
    """Override the default orchestrator (tests)."""
    global _default
    _default = orch
