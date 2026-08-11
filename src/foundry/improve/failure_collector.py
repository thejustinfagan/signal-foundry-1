"""
Failure collector — persist signatures and propose eval cases under evals/_inbox/.

Never mutates golden eval_set.json / scenarios.json. Human review merges inbox.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select

from src.foundry.db import ensure_db_ready, get_session_factory
from src.foundry.idempotency import content_hash
from src.foundry.models import FailureSignatureRow
from src.shared.logger import get_logger

logger = get_logger("foundry.improve.failure_collector")

# Repo-relative default inbox
_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_INBOX_DIR = _REPO_ROOT / "evals" / "_inbox"

# Normalize volatile bits out of error text before hashing
_VOLATILE_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"
    r"|\b[0-9a-f]{32,64}\b"
    r"|\d{4}-\d{2}-\d{2}T[\d:.+-]+Z?"
    r"|/\S+",
    re.IGNORECASE,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_text(text: str, max_len: int = 400) -> str:
    t = (text or "").strip().lower()
    t = _VOLATILE_RE.sub("<id>", t)
    t = re.sub(r"\s+", " ", t)
    return t[:max_len]


def failure_signature_hash(
    *,
    task: str,
    failure_type: Optional[str] = None,
    failure_modes: Optional[list[str]] = None,
    error_text: str = "",
    input_fingerprint: Optional[dict[str, Any]] = None,
) -> str:
    """Stable sha256 of a production failure signature for dedupe.

    Uses task + failure_type + sorted modes + normalized error + optional
    redacted input keys (not full payloads).
    """
    modes = sorted(str(m) for m in (failure_modes or []) if m)
    fp: dict[str, Any] = {
        "task": (task or "").strip().lower(),
        "failure_type": (failure_type or "").strip().lower() or "unknown",
        "failure_modes": modes,
        "error": _normalize_text(error_text),
    }
    if input_fingerprint:
        # Keep only stable scalar keys
        safe = {
            k: v
            for k, v in sorted(input_fingerprint.items())
            if isinstance(v, (str, int, float, bool)) and k not in ("api_key", "token", "password")
        }
        fp["input"] = safe
    return content_hash(fp)


def _inbox_dir(inbox_dir: Optional[Path] = None) -> Path:
    d = Path(inbox_dir) if inbox_dir is not None else DEFAULT_INBOX_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


async def propose_eval_case(
    *,
    task: str,
    failure_type: Optional[str] = None,
    failure_modes: Optional[list[str]] = None,
    error_text: str = "",
    input_payload: Optional[dict[str, Any]] = None,
    result_summary: Optional[dict[str, Any]] = None,
    trace_id: str = "",
    job_id: str = "",
    inbox_dir: Optional[Path] = None,
    tags: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Write a proposed eval case under evals/_inbox/ if signature is new.

    Returns:
        {
          "signature_hash": str,
          "created": bool,          # False if dedupe hit
          "inbox_path": str | None,
          "count": int,
        }
    """
    modes = list(failure_modes or [])
    # Fingerprint uses a thin slice of input (ids / urls / skill names)
    input_fp: dict[str, Any] = {}
    if input_payload:
        for key in (
            "skill_name",
            "repo",
            "owner",
            "url",
            "target_url",
            "cik",
            "ticker",
            "accession",
            "task_description",
            "query",
        ):
            if key in input_payload and input_payload[key] is not None:
                input_fp[key] = input_payload[key]

    sig = failure_signature_hash(
        task=task,
        failure_type=failure_type,
        failure_modes=modes,
        error_text=error_text,
        input_fingerprint=input_fp or None,
    )

    await ensure_db_ready()
    factory = get_session_factory()
    async with factory() as session:
        existing = (
            await session.execute(
                select(FailureSignatureRow).where(FailureSignatureRow.signature_hash == sig)
            )
        ).scalar_one_or_none()

        if existing is not None:
            existing.count = int(existing.count or 0) + 1
            existing.last_seen_at = _utcnow()
            if trace_id:
                existing.sample_trace_id = trace_id
            if job_id:
                existing.sample_job_id = job_id
            await session.commit()
            logger.info(
                "failure_signature_dedupe",
                signature_hash=sig[:16],
                count=existing.count,
                task=task,
            )
            return {
                "signature_hash": sig,
                "created": False,
                "inbox_path": existing.inbox_path or None,
                "count": existing.count,
            }

        # New signature → write inbox proposal
        dest = _inbox_dir(inbox_dir)
        task_slug = re.sub(r"[^a-z0-9_]+", "_", (task or "unknown").lower())
        ts = _utcnow().strftime("%Y%m%dT%H%M%SZ")
        filename = f"{task_slug}_{sig[:12]}_{ts}.json"
        path = dest / filename

        proposal = {
            "schema": "foundry.inbox_case.v1",
            "status": "proposed",
            "review_required": True,
            "do_not_auto_merge": True,
            "signature_hash": sig,
            "task": task,
            "failure_type": failure_type or "unknown",
            "failure_modes": modes,
            "tags": tags or ["production_failure", "proposed"],
            "trace_id": trace_id,
            "job_id": job_id,
            "error_text": (error_text or "")[:2000],
            "input": input_payload or {},
            "result_summary": result_summary or {},
            "created_at": _utcnow().isoformat(),
            "instructions": (
                "Human review: promote into the task eval_set.json / scenarios.json "
                "only after redacting secrets and confirming reproducibility. "
                "Never auto-merge this file into golden sets."
            ),
        }
        path.write_text(json.dumps(proposal, indent=2, default=str) + "\n", encoding="utf-8")

        row = FailureSignatureRow(
            signature_hash=sig,
            task=task,
            failure_type=failure_type or "unknown",
            failure_modes_json=json.dumps(modes),
            sample_trace_id=trace_id,
            sample_job_id=job_id,
            inbox_path=str(path),
            count=1,
            last_seen_at=_utcnow(),
            created_at=_utcnow(),
            meta_json=json.dumps({"filename": filename}),
        )
        session.add(row)
        await session.commit()

        logger.info(
            "failure_inbox_proposed",
            signature_hash=sig[:16],
            path=str(path),
            task=task,
        )
        return {
            "signature_hash": sig,
            "created": True,
            "inbox_path": str(path),
            "count": 1,
        }


async def list_inbox_cases(inbox_dir: Optional[Path] = None) -> list[dict[str, Any]]:
    """List proposed cases currently on disk under evals/_inbox/."""
    dest = _inbox_dir(inbox_dir)
    rows: list[dict[str, Any]] = []
    for p in sorted(dest.glob("*.json")):
        if p.name.upper() == "README.MD" or p.name == "README.md":
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data["_path"] = str(p)
                rows.append(data)
        except (json.JSONDecodeError, OSError) as e:
            rows.append({"_path": str(p), "error": str(e)[:120]})
    return rows


async def collect_from_job_record(
    job: Any,
    *,
    input_payload: Optional[dict[str, Any]] = None,
    inbox_dir: Optional[Path] = None,
) -> Optional[dict[str, Any]]:
    """If job failed/partial with failure modes, propose an inbox case."""
    status = job.status.value if hasattr(job.status, "value") else str(getattr(job, "status", ""))
    if status not in ("failed", "partial"):
        return None
    modes = list(getattr(job, "failure_modes", None) or [])
    if not modes and not getattr(job, "failure_type", None):
        return None
    result = getattr(job, "result_summary", None) or {}
    if not isinstance(result, dict):
        result = {}
    error_text = str(result.get("error") or result.get("message") or "")
    return await propose_eval_case(
        task=getattr(job, "task", "") or "",
        failure_type=getattr(job, "failure_type", None),
        failure_modes=modes,
        error_text=error_text,
        input_payload=input_payload,
        result_summary=result,
        trace_id=getattr(job, "trace_id", "") or "",
        job_id=getattr(job, "job_id", "") or "",
        inbox_dir=inbox_dir,
    )
