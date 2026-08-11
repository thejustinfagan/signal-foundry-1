"""
SQLAlchemy ORM models for Foundry persistence.

Tables: runs, events, packs, cost_records, prompt_versions, outbox,
failure_signatures, calibration_samples, promotion_events.

"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import DateTime, Float, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Declarative base for foundry tables."""


class RunRow(Base):
    """Durable job / run ledger."""

    __tablename__ = "runs"
    __table_args__ = (
        UniqueConstraint("input_hash", "pipeline_version", name="uq_runs_input_pipeline"),
    )

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    trace_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    task: Mapped[str] = mapped_column(String(64), default="", index=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    input_hash: Mapped[str] = mapped_column(String(64), default="")
    pipeline_version: Mapped[str] = mapped_column(String(64), default="default")
    # Worker needs the original payload to re-execute (Phase 2)
    input_json: Mapped[str] = mapped_column(Text, default="{}")
    result_json: Mapped[str] = mapped_column(Text, default="{}")
    pack_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    failure_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    failure_modes_json: Mapped[str] = mapped_column(Text, default="[]")
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    worker_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    claimed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class EventRow(Base):
    """Append-only event log (Phase 1 storage; bus comes in Phase 2)."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    event_type: Mapped[str] = mapped_column(String(64), default="")
    source: Mapped[str] = mapped_column(String(64), default="api")
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    payload_hash: Mapped[str] = mapped_column(String(64), default="")
    trace_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    job_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class PackRow(Base):
    """Evidence pack index (full JSON lives on disk)."""

    __tablename__ = "packs"

    pack_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    trace_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    task: Mapped[str] = mapped_column(String(64), default="")
    input_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    pipeline_version: Mapped[str] = mapped_column(String(64), default="default")
    status: Mapped[str] = mapped_column(String(32), default="success")
    path: Mapped[str] = mapped_column(Text, default="")
    meta_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class CostRecordRow(Base):
    """Optional durable cost ledger row (dual-write from CostTracker later)."""

    __tablename__ = "cost_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trace_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    task: Mapped[str] = mapped_column(String(64), default="")
    operation: Mapped[str] = mapped_column(String(64), default="")
    model: Mapped[str] = mapped_column(String(128), default="")
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class PromptVersionRow(Base):
    """Prompt registry row (filesystem remains source of truth in Phase 1)."""

    __tablename__ = "prompt_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stem: Mapped[str] = mapped_column(String(128), default="", index=True)
    version: Mapped[str] = mapped_column(String(32), default="")
    task: Mapped[str] = mapped_column(String(64), default="")
    is_active: Mapped[int] = mapped_column(Integer, default=0)
    path: Mapped[str] = mapped_column(Text, default="")
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class OutboxRow(Base):
    """Transactional outbox for gated publish (webhook / filesystem)."""

    __tablename__ = "outbox"

    outbox_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    channel: Mapped[str] = mapped_column(String(32), default="filesystem", index=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    content_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    target: Mapped[str] = mapped_column(Text, default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    last_error: Mapped[str] = mapped_column(Text, default="")
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class FailureSignatureRow(Base):
    """Stable failure fingerprints for inbox proposal dedupe (Phase 3)."""

    __tablename__ = "failure_signatures"
    __table_args__ = (
        UniqueConstraint("signature_hash", name="uq_failure_signatures_hash"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    signature_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    task: Mapped[str] = mapped_column(String(64), default="", index=True)
    failure_type: Mapped[str] = mapped_column(String(64), default="")
    failure_modes_json: Mapped[str] = mapped_column(Text, default="[]")
    sample_trace_id: Mapped[str] = mapped_column(String(64), default="")
    sample_job_id: Mapped[str] = mapped_column(String(64), default="")
    inbox_path: Mapped[str] = mapped_column(Text, default="")
    count: Mapped[int] = mapped_column(Integer, default=1)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    meta_json: Mapped[str] = mapped_column(Text, default="{}")


class CalibrationSampleRow(Base):
    """(confidence, outcome) pairs for offline reliability / ECE (Phase 3)."""

    __tablename__ = "calibration_samples"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task: Mapped[str] = mapped_column(String(64), default="", index=True)
    trace_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    outcome_success: Mapped[int] = mapped_column(Integer, default=0)  # 1=success, 0=fail
    label: Mapped[str] = mapped_column(String(64), default="")
    source: Mapped[str] = mapped_column(String(64), default="run")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    meta_json: Mapped[str] = mapped_column(Text, default="{}")


class PromotionEventRow(Base):
    """Audit log for prompt promotion / rollback (HITL required)."""

    __tablename__ = "promotion_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    stem: Mapped[str] = mapped_column(String(128), default="", index=True)
    task: Mapped[str] = mapped_column(String(64), default="")
    from_version: Mapped[str] = mapped_column(String(32), default="")
    to_version: Mapped[str] = mapped_column(String(32), default="")
    action: Mapped[str] = mapped_column(String(32), default="promote")  # promote|rollback|reject
    confirmed_by: Mapped[str] = mapped_column(String(128), default="")
    active_report_path: Mapped[str] = mapped_column(Text, default="")
    candidate_report_path: Mapped[str] = mapped_column(Text, default="")
    floors_json: Mapped[str] = mapped_column(Text, default="{}")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
