"""
HTTP manual intake — existing API / job create as an adapter.
"""

from __future__ import annotations

import uuid
from typing import Any, Optional

from src.foundry.idempotency import content_hash
from src.foundry.intake.base import IntakeAdapter, IntakeResult
from src.foundry.schemas import FoundryEvent


class HttpManualIntake(IntakeAdapter):
    """Map a manual job-create body into a FoundryEvent."""

    name = "http_manual"

    async def adapt(
        self,
        raw: Any,
        *,
        headers: Optional[dict[str, str]] = None,
        trace_id: str = "",
    ) -> IntakeResult:
        _ = headers
        if not isinstance(raw, dict):
            return IntakeResult(accepted=False, error="payload must be an object", status_code=400)

        task = str(raw.get("task") or "").strip()
        if not task:
            return IntakeResult(accepted=False, error="task is required", status_code=400)

        input_payload = raw.get("input") if isinstance(raw.get("input"), dict) else {}
        # Allow flat body: task + fields as input
        if not input_payload:
            input_payload = {k: v for k, v in raw.items() if k not in ("task", "pipeline_version", "trace_id", "event_type")}

        pipeline_version = str(raw.get("pipeline_version") or "default")
        tid = trace_id or str(raw.get("trace_id") or uuid.uuid4())
        payload = {
            "task": task,
            "pipeline_version": pipeline_version,
            **input_payload,
        }
        ph = content_hash(payload)
        event = FoundryEvent(
            event_id=str(uuid.uuid4()),
            event_type=str(raw.get("event_type") or "job.create"),
            source="api",
            payload=payload,
            payload_hash=ph,
            trace_id=tid,
            idempotency_key=ph,
        )
        return IntakeResult(events=[event], accepted=True, meta={"task": task})
