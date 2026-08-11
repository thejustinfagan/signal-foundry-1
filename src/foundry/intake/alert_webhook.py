"""
Generic alert webhook intake — JSON body → triage → Foundry job.

Schema (flexible):
{
  "source": "pagerduty|grafana|custom",
  "severity": "warning|error|critical",   # optional
  "title": "...",
  "message": "...",
  "task": "task1_cicd|task2_browser|task3_sec",  # optional hint
  "payload": { ... task-specific input ... },
  "labels": {}
}
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone
from typing import Any, Optional

from src.foundry.intake.base import IntakeResult
from src.foundry.schemas import FoundryEvent
from src.shared.logger import get_logger

logger = get_logger("foundry.intake.alert")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def verify_alert_signature(
    body: bytes,
    signature_header: str,
    secret: str,
) -> bool:
    """HMAC-SHA256 hex digest; header may be raw hex or ``sha256=<hex>``."""
    if not secret:
        return True  # open when no secret configured
    if not signature_header:
        return False
    sig = signature_header.strip()
    if sig.lower().startswith("sha256="):
        sig = sig.split("=", 1)[1].strip()
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


def normalize_alert_body(data: dict[str, Any]) -> dict[str, Any]:
    """Map common alert fields into a Foundry-friendly payload."""
    nested = data.get("payload") if isinstance(data.get("payload"), dict) else {}
    out = dict(nested)
    # Promote common keys
    for key in (
        "skill_name",
        "repo",
        "owner",
        "url",
        "target_url",
        "task_description",
        "cik",
        "ticker",
        "accession",
        "query",
    ):
        if key in data and key not in out:
            out[key] = data[key]
    # Alert metadata kept for triage
    out.setdefault(
        "_alert",
        {
            "source": data.get("source") or data.get("alert_source") or "alert",
            "severity": data.get("severity") or data.get("level") or "info",
            "title": data.get("title") or data.get("summary") or "",
            "message": data.get("message") or data.get("description") or "",
            "labels": data.get("labels") or {},
        },
    )
    task = data.get("task") or nested.get("task")
    if task:
        out["task"] = task
    # Infer task from content if missing
    if "task" not in out:
        if out.get("cik") or out.get("accession") or out.get("ticker"):
            out["task"] = "task3_sec"
        elif out.get("url") or out.get("target_url") or out.get("task_description"):
            out["task"] = "task2_browser"
        elif out.get("skill_name") or out.get("repo"):
            out["task"] = "task1_cicd"
    return out


class AlertWebhookIntake:
    """Adapt generic alert JSON into FoundryEvent(s)."""

    def __init__(self, *, webhook_secret: str = "") -> None:
        self.webhook_secret = webhook_secret or ""

    async def adapt(
        self,
        body: bytes | dict[str, Any],
        *,
        headers: Optional[dict[str, str]] = None,
        trace_id: str = "",
    ) -> IntakeResult:
        headers = {k.lower(): v for k, v in (headers or {}).items()}
        raw: bytes
        if isinstance(body, dict):
            raw = json.dumps(body).encode("utf-8")
            data = body
        else:
            raw = body
            if self.webhook_secret:
                sig = headers.get("x-foundry-signature") or headers.get(
                    "x-hub-signature-256", ""
                )
                if not verify_alert_signature(raw, sig, self.webhook_secret):
                    return IntakeResult(
                        accepted=False,
                        events=[],
                        status_code=401,
                        error="invalid alert signature",
                    )
            try:
                data = json.loads(raw.decode("utf-8") or "{}")
            except json.JSONDecodeError:
                return IntakeResult(
                    accepted=False,
                    events=[],
                    status_code=400,
                    error="invalid JSON body",
                )

        if not isinstance(data, dict):
            return IntakeResult(
                accepted=False,
                events=[],
                status_code=400,
                error="alert body must be a JSON object",
            )

        # Drop noise severities if marked
        severity = str(data.get("severity") or data.get("level") or "").lower()
        if severity in ("debug", "noise") or data.get("skip") is True:
            return IntakeResult(
                accepted=True,
                events=[],
                status_code=200,
                meta={"dropped": True, "reason": "noise"},
            )

        payload = normalize_alert_body(data)
        task = str(payload.get("task") or "task1_cicd")
        event = FoundryEvent(
            event_type="alert.received",
            source=str(data.get("source") or "alert_webhook"),
            payload=payload,
            trace_id=trace_id or "",
            occurred_at=_utcnow(),
        )
        # Ensure task is on payload for triage
        event.payload["task"] = task
        return IntakeResult(
            accepted=True,
            events=[event],
            status_code=200,
            meta={"task": task, "severity": severity},
        )
