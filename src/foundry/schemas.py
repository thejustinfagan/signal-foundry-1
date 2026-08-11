"""
Pydantic schemas for the Foundry platform spine (Phase 1).
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class JobStatus(str, Enum):
    """Lifecycle status for a durable foundry job."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


class FoundryEvent(BaseModel):
    """Canonical event envelope (used later by bus; stored in Phase 1)."""

    event_id: str = ""
    event_type: str
    source: str = "api"
    payload: dict[str, Any] = Field(default_factory=dict)
    payload_hash: str = ""
    trace_id: str = ""
    occurred_at: datetime = Field(default_factory=_utcnow)
    idempotency_key: str = ""


class JobRecord(BaseModel):
    """API-facing job record."""

    job_id: str
    trace_id: str = ""
    task: str
    status: JobStatus = JobStatus.PENDING
    input_hash: str = ""
    pipeline_version: str = "default"
    result_summary: dict[str, Any] = Field(default_factory=dict)
    pack_id: Optional[str] = None
    failure_type: Optional[str] = None
    failure_modes: list[str] = Field(default_factory=list)
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None


class EvidencePackMeta(BaseModel):
    """Evidence pack schema v1 metadata (on-disk JSON + DB row)."""

    pack_version: str = "1"
    pack_id: str
    trace_id: str = ""
    task: str
    input_hash: str = ""
    content_hash: str = ""
    model_id: str = ""
    prompt_versions: dict[str, str] = Field(default_factory=dict)
    pipeline_version: str = "default"
    status: str = "success"
    failure_type: Optional[str] = None
    failure_modes: list[str] = Field(default_factory=list)
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    stages_used: list[str] = Field(default_factory=list)
    artifacts: dict[str, str] = Field(default_factory=dict)
    created_at: str = ""
    # Extra structured fields (item hashes, filing keys, etc.)
    extras: dict[str, Any] = Field(default_factory=dict)


class GateDecision(BaseModel):
    """Publish gate decision (stub schema for Phase 2 wiring)."""

    allowed: bool
    reasons: list[str] = Field(default_factory=list)
    policy: str = "phase1_noop"
    job_id: str = ""
    content_hash: str = ""


class IdempotencyKey(BaseModel):
    """Stable identity for jobs / packs."""

    input_hash: str
    pipeline_version: str = "default"
    task: str = ""


class CreateJobRequest(BaseModel):
    """Request body for POST /api/v1/foundry/jobs."""

    task: str = Field(..., description="task1_cicd | task2_browser | task3_sec")
    input: dict[str, Any] = Field(default_factory=dict, description="Task input payload")
    pipeline_version: str = Field(default="default")
    trace_id: Optional[str] = None
    # Optional: record already-completed work (dual-write from sync APIs)
    status: Optional[JobStatus] = None
    result_summary: dict[str, Any] = Field(default_factory=dict)
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    failure_type: Optional[str] = None
    failure_modes: list[str] = Field(default_factory=list)


class CreateJobResponse(BaseModel):
    """Response for job create (includes idempotent replay flag)."""

    job: JobRecord
    created: bool = True
    message: str = ""


class PackResponse(BaseModel):
    """Evidence pack fetch response."""

    pack: EvidencePackMeta
    path: str = ""
