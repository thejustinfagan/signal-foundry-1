"""
Deterministic triage classifier — drop noise, route task, estimate cost tier.

No LLM calls. Rules only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from src.foundry.schemas import FoundryEvent
from src.shared.logger import get_logger

logger = get_logger("foundry.triage")


class CostTier(str, Enum):
    """Relative expected cost of processing an event/job."""

    FREE = "free"  # drop / skip
    LOW = "low"  # rule-only / dry-run
    MEDIUM = "medium"  # typical task run
    HIGH = "high"  # browser / multi-LLM / vision


class TriageAction(str, Enum):
    """What the worker should do after triage."""

    PROCESS = "process"
    DROP = "drop"
    DEFER = "defer"


@dataclass
class TriageDecision:
    """Result of deterministic triage."""

    action: TriageAction
    task: str = ""
    cost_tier: CostTier = CostTier.MEDIUM
    reasons: list[str] = field(default_factory=list)
    route_hint: str = ""
    pipeline_version: str = "default"
    priority: int = 50  # lower = sooner

    @property
    def should_process(self) -> bool:
        return self.action == TriageAction.PROCESS


# Noise sources / event types we never spend LLM budget on
_DROP_EVENT_TYPES = frozenset(
    {
        "ping",
        "health",
        "github.ping",
        "github.watch",
        "github.star",
        "github.fork",
        "github.member",
        "github.meta",
        "noise",
        "bot.spam",
    }
)

_DROP_SOURCES = frozenset({"healthcheck", "noise", "scanner", "bot_noise"})

# Cheap keywords that map to task1 dry-run skill checks
_T1_SKILL_HINTS = (
    "lint",
    "test",
    "audit",
    "security",
    "scan",
    "release",
    "build",
    "ci",
    "dependency",
)

_T2_HINTS = ("browser", "scrape", "navigate", "click", "page", "website", "url")
_T3_HINTS = ("10-k", "10k", "sec", "edgar", "filing", "cik", "accession", "item 1a")


def triage_event(event: FoundryEvent | dict[str, Any]) -> TriageDecision:
    """Classify a FoundryEvent (or dict) into a triage decision."""
    if isinstance(event, FoundryEvent):
        event_type = (event.event_type or "").lower()
        source = (event.source or "").lower()
        payload = event.payload or {}
        trace_id = event.trace_id or ""
    else:
        event_type = str(event.get("event_type") or event.get("type") or "").lower()
        source = str(event.get("source") or "").lower()
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else dict(event)
        trace_id = str(event.get("trace_id") or "")

    reasons: list[str] = []

    # --- Drop rules ---
    if event_type in _DROP_EVENT_TYPES:
        reasons.append(f"drop_event_type:{event_type}")
        return TriageDecision(
            action=TriageAction.DROP,
            cost_tier=CostTier.FREE,
            reasons=reasons,
        )
    if source in _DROP_SOURCES:
        reasons.append(f"drop_source:{source}")
        return TriageDecision(
            action=TriageAction.DROP,
            cost_tier=CostTier.FREE,
            reasons=reasons,
        )
    if payload.get("_noise") is True or payload.get("skip") is True:
        reasons.append("payload_noise_flag")
        return TriageDecision(
            action=TriageAction.DROP,
            cost_tier=CostTier.FREE,
            reasons=reasons,
        )

    # Explicit task in payload wins
    task = str(payload.get("task") or "").strip()
    if not task:
        task = _infer_task(event_type, payload, reasons)
    else:
        reasons.append(f"explicit_task:{task}")

    if not task:
        reasons.append("no_task_route")
        return TriageDecision(
            action=TriageAction.DROP,
            cost_tier=CostTier.FREE,
            reasons=reasons,
        )

    # Normalize aliases
    task = _normalize_task(task)
    if task not in ("task1_cicd", "task2_browser", "task3_sec"):
        reasons.append(f"unknown_task:{task}")
        return TriageDecision(
            action=TriageAction.DROP,
            cost_tier=CostTier.FREE,
            reasons=reasons,
        )

    cost_tier = _estimate_cost_tier(task, payload)
    pipeline_version = str(payload.get("pipeline_version") or _default_pipeline(task))
    priority = _priority(task, cost_tier, payload)

    # Defer high-cost work if marked low-priority after hours (simple flag)
    if payload.get("defer") is True:
        reasons.append("defer_flag")
        return TriageDecision(
            action=TriageAction.DEFER,
            task=task,
            cost_tier=cost_tier,
            reasons=reasons,
            pipeline_version=pipeline_version,
            priority=priority + 20,
            route_hint=task,
        )

    reasons.append(f"route:{task}")
    reasons.append(f"cost_tier:{cost_tier.value}")
    logger.info(
        "triage_decision",
        action="process",
        task=task,
        cost_tier=cost_tier.value,
        trace_id=trace_id[:12] if trace_id else "",
        reasons=reasons[:6],
    )
    return TriageDecision(
        action=TriageAction.PROCESS,
        task=task,
        cost_tier=cost_tier,
        reasons=reasons,
        route_hint=task,
        pipeline_version=pipeline_version,
        priority=priority,
    )


def triage_job(
    task: str,
    input_payload: dict[str, Any],
    *,
    pipeline_version: str = "default",
) -> TriageDecision:
    """Triage an already-routed job (worker path)."""
    event = FoundryEvent(
        event_type="job.execute",
        source="jobs",
        payload={
            "task": task,
            "pipeline_version": pipeline_version,
            **(input_payload or {}),
        },
    )
    decision = triage_event(event)
    # Jobs already have a task — never drop for missing route unless noise flags
    if decision.action == TriageAction.DROP and "no_task_route" not in " ".join(decision.reasons):
        return decision
    if decision.action == TriageAction.DROP and task in ("task1_cicd", "task2_browser", "task3_sec"):
        if input_payload.get("_noise") or input_payload.get("skip"):
            return decision
        # Re-process known task jobs even if event_type heuristics failed
        return TriageDecision(
            action=TriageAction.PROCESS,
            task=task,
            cost_tier=_estimate_cost_tier(task, input_payload),
            reasons=["job_task_override"] + decision.reasons,
            route_hint=task,
            pipeline_version=pipeline_version or _default_pipeline(task),
            priority=_priority(task, _estimate_cost_tier(task, input_payload), input_payload),
        )
    if not decision.task:
        decision.task = task
    if pipeline_version and decision.pipeline_version == "default":
        decision.pipeline_version = pipeline_version
    return decision


def _normalize_task(task: str) -> str:
    t = task.strip().lower().replace("-", "_")
    aliases = {
        "t1": "task1_cicd",
        "task1": "task1_cicd",
        "cicd": "task1_cicd",
        "skills": "task1_cicd",
        "t2": "task2_browser",
        "task2": "task2_browser",
        "browser": "task2_browser",
        "t3": "task3_sec",
        "task3": "task3_sec",
        "sec": "task3_sec",
        "sec_10k": "task3_sec",
    }
    return aliases.get(t, t)


def _infer_task(event_type: str, payload: dict[str, Any], reasons: list[str]) -> str:
    et = event_type.lower()
    if et.startswith("github.") or et in ("push", "pull_request", "workflow_run"):
        reasons.append("infer:github→task1")
        return "task1_cicd"
    if et.startswith("sec.") or et in ("filing", "10k", "10-k"):
        reasons.append("infer:sec→task3")
        return "task3_sec"
    if et.startswith("browser.") or et in ("scrape", "navigate"):
        reasons.append("infer:browser→task2")
        return "task2_browser"

    blob = " ".join(
        str(v)
        for v in (
            payload.get("skill_name"),
            payload.get("task_description"),
            payload.get("description"),
            payload.get("query"),
            payload.get("repo_url"),
            payload.get("cik"),
            payload.get("filing_url"),
            payload.get("target_url"),
        )
        if v
    ).lower()

    if payload.get("cik") or payload.get("accession_number") or payload.get("filing_url"):
        reasons.append("infer:payload_sec")
        return "task3_sec"
    if payload.get("repo_url") or payload.get("skill_name"):
        reasons.append("infer:payload_cicd")
        return "task1_cicd"
    if payload.get("task_description") or payload.get("target_url"):
        reasons.append("infer:payload_browser")
        return "task2_browser"

    if any(h in blob for h in _T3_HINTS):
        reasons.append("infer:text_sec")
        return "task3_sec"
    if any(h in blob for h in _T1_SKILL_HINTS) and ("github" in blob or "repo" in blob or "http" in blob):
        reasons.append("infer:text_cicd")
        return "task1_cicd"
    if any(h in blob for h in _T2_HINTS):
        reasons.append("infer:text_browser")
        return "task2_browser"
    return ""


def _estimate_cost_tier(task: str, payload: dict[str, Any]) -> CostTier:
    if payload.get("skip_llm") is True and task == "task3_sec":
        return CostTier.LOW
    if payload.get("dry_run") is True and task == "task1_cicd":
        return CostTier.LOW
    if payload.get("use_vision") is True:
        return CostTier.HIGH
    if task == "task2_browser":
        return CostTier.HIGH
    if task == "task3_sec" and not payload.get("skip_llm"):
        return CostTier.MEDIUM
    if task == "task1_cicd":
        skill = str(payload.get("skill_name") or "").lower()
        if "release" in skill or "build" in skill:
            return CostTier.MEDIUM
        return CostTier.LOW
    return CostTier.MEDIUM


def _default_pipeline(task: str) -> str:
    return {
        "task1_cicd": "cicd-skill-1",
        "task2_browser": "browser-agent-1",
        "task3_sec": "sec-extract-1",
    }.get(task, "default")


def _priority(task: str, cost_tier: CostTier, payload: dict[str, Any]) -> int:
    base = {"task1_cicd": 30, "task3_sec": 40, "task2_browser": 60}.get(task, 50)
    if cost_tier == CostTier.HIGH:
        base += 10
    if cost_tier == CostTier.LOW:
        base -= 10
    if payload.get("priority") is not None:
        try:
            return int(payload["priority"])
        except (TypeError, ValueError):
            pass
    return base
