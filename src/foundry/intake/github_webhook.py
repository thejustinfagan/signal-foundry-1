"""
GitHub webhook intake with HMAC SHA-256 signature verification.

Maps push / pull_request (and workflow_run) events to FoundryEvents for Task 1.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from typing import Any, Optional

from src.foundry.idempotency import content_hash
from src.foundry.intake.base import IntakeAdapter, IntakeResult
from src.foundry.schemas import FoundryEvent
from src.shared.logger import get_logger

logger = get_logger("foundry.intake.github")


def verify_github_signature(
    body: bytes,
    signature_header: str,
    secret: str,
) -> bool:
    """Verify ``X-Hub-Signature-256: sha256=<hex>`` against ``secret``.

    Returns False when secret is empty, header missing/malformed, or mismatch.
    """
    if not secret:
        return False
    if not signature_header:
        return False
    header = signature_header.strip()
    if not header.startswith("sha256="):
        return False
    their = header[len("sha256=") :].strip().lower()
    if not their:
        return False
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, their)


class GitHubWebhookIntake(IntakeAdapter):
    """Verify GitHub webhooks and map to task1_cicd FoundryEvents."""

    name = "github_webhook"

    def __init__(self, webhook_secret: str = "", default_skill: str = "lint-and-test") -> None:
        self.webhook_secret = webhook_secret
        self.default_skill = default_skill

    async def adapt(
        self,
        raw: Any,
        *,
        headers: Optional[dict[str, str]] = None,
        trace_id: str = "",
    ) -> IntakeResult:
        headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}

        # Signature verification when secret configured
        body_bytes: bytes
        if isinstance(raw, (bytes, bytearray)):
            body_bytes = bytes(raw)
            import json

            try:
                payload = json.loads(body_bytes.decode("utf-8"))
            except Exception:
                return IntakeResult(accepted=False, error="invalid JSON body", status_code=400)
        elif isinstance(raw, dict):
            payload = raw
            import json

            body_bytes = json.dumps(raw, separators=(",", ":"), sort_keys=True).encode("utf-8")
        else:
            return IntakeResult(accepted=False, error="unsupported body type", status_code=400)

        if self.webhook_secret:
            sig = headers.get("x-hub-signature-256") or headers.get("x-hub-signature") or ""
            # Only SHA-256 supported for security (reject sha1)
            if not sig.startswith("sha256="):
                logger.warning("github_webhook_bad_signature_header")
                return IntakeResult(
                    accepted=False,
                    error="invalid or missing X-Hub-Signature-256",
                    status_code=401,
                )
            # Prefer raw body when provided as bytes for exact HMAC
            if not isinstance(raw, (bytes, bytearray)):
                # Without raw bytes we cannot safely verify — reject if secret set
                return IntakeResult(
                    accepted=False,
                    error="signature verification requires raw body bytes",
                    status_code=401,
                )
            if not verify_github_signature(body_bytes, sig, self.webhook_secret):
                logger.warning("github_webhook_signature_mismatch")
                return IntakeResult(
                    accepted=False,
                    error="invalid webhook signature",
                    status_code=401,
                )

        event_name = headers.get("x-github-event") or str(payload.get("action") or "unknown")
        delivery = headers.get("x-github-delivery") or str(uuid.uuid4())

        # Ping → noise drop candidate
        if event_name == "ping":
            event = FoundryEvent(
                event_id=delivery,
                event_type="github.ping",
                source="github_webhook",
                payload={"zen": payload.get("zen"), "hook_id": payload.get("hook_id")},
                payload_hash=content_hash(payload),
                trace_id=trace_id or delivery,
                idempotency_key=delivery,
            )
            return IntakeResult(events=[event], accepted=True, meta={"github_event": "ping"})

        # Map actionable events → task1
        if event_name not in ("push", "pull_request", "workflow_run", "check_suite"):
            event = FoundryEvent(
                event_id=delivery,
                event_type=f"github.{event_name}",
                source="github_webhook",
                payload={"github_event": event_name, "action": payload.get("action")},
                payload_hash=content_hash({"delivery": delivery, "event": event_name}),
                trace_id=trace_id or delivery,
                idempotency_key=delivery,
            )
            return IntakeResult(events=[event], accepted=True, meta={"github_event": event_name})

        repo = payload.get("repository") or {}
        repo_url = (
            repo.get("clone_url")
            or repo.get("html_url")
            or repo.get("ssh_url")
            or ""
        )
        if repo_url.endswith(".git"):
            # keep clone_url style
            pass
        full_name = repo.get("full_name") or ""
        if not repo_url and full_name:
            repo_url = f"https://github.com/{full_name}"

        branch = "main"
        if event_name == "push":
            ref = str(payload.get("ref") or "")
            if ref.startswith("refs/heads/"):
                branch = ref[len("refs/heads/") :]
        elif event_name == "pull_request":
            pr = payload.get("pull_request") or {}
            branch = (pr.get("head") or {}).get("ref") or branch
            # only process opened/synchronize/reopened
            action = str(payload.get("action") or "")
            if action not in ("opened", "synchronize", "reopened", "ready_for_review"):
                event = FoundryEvent(
                    event_id=delivery,
                    event_type="github.pull_request",
                    source="github_webhook",
                    payload={"action": action, "skip": True, "task": "task1_cicd"},
                    payload_hash=content_hash({"delivery": delivery, "action": action}),
                    trace_id=trace_id or delivery,
                    idempotency_key=delivery,
                )
                return IntakeResult(events=[event], accepted=True, meta={"skipped_action": action})

        skill = self.default_skill
        # Prefer security scan on dependency file touches if available in commits
        commits = payload.get("commits") or []
        touched = " ".join(
            " ".join(c.get("added") or []) + " " + " ".join(c.get("modified") or [])
            for c in commits
            if isinstance(c, dict)
        ).lower()
        if any(x in touched for x in ("requirements", "package-lock", "poetry.lock", "go.sum", "cargo.lock")):
            skill = "dependency-audit"

        job_payload = {
            "task": "task1_cicd",
            "skill_name": skill,
            "repo_url": repo_url,
            "branch": branch,
            "dry_run": True,  # safety default
            "github_event": event_name,
            "github_delivery": delivery,
            "repository": full_name,
            "pipeline_version": "cicd-skill-1",
        }
        ph = content_hash(job_payload)
        event = FoundryEvent(
            event_id=delivery,
            event_type=f"github.{event_name}",
            source="github_webhook",
            payload=job_payload,
            payload_hash=ph,
            trace_id=trace_id or delivery,
            idempotency_key=delivery,
        )
        logger.info(
            "github_webhook_adapted",
            github_event=event_name,
            repo=full_name,
            branch=branch,
            skill=skill,
            delivery=delivery[:12],
        )
        return IntakeResult(
            events=[event],
            accepted=True,
            meta={"github_event": event_name, "repo": full_name, "skill": skill},
        )
