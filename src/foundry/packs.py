"""
Evidence pack builder/writer (schema v1).

Writes redacted JSON packs under ``settings.evidence_pack_dir`` and indexes
them in the ``packs`` table.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select

from src.foundry.db import get_session_factory
from src.foundry.idempotency import content_hash
from src.foundry.metrics_export import get_foundry_metrics
from src.foundry.models import PackRow
from src.foundry.schemas import EvidencePackMeta
from src.shared.logger import get_logger

logger = get_logger("foundry.packs")

# Patterns that must never land in durable packs
_SECRET_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"(?i)(api[_-]?key|token|password|secret|authorization)\s*[:=]\s*\S+"),
    re.compile(r"(?i)github_pat_[A-Za-z0-9_]+"),
    re.compile(r"(?i)ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)sk-or-v1-[A-Za-z0-9]+"),
    re.compile(r"(?i)sk-[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)nvapi-[A-Za-z0-9_-]+"),
    re.compile(r"(?i)lsv2_pt_[A-Za-z0-9_]+"),
    re.compile(r"https://[^/\s]*:[^@/\s]+@"),  # credentials in URL
]

_REDACT_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "token",
        "password",
        "secret",
        "authorization",
        "github_token",
        "user_openrouter_key",
        "user_nvidia_key",
        "user_api_key",
        "openrouter_api_key",
        "nvidia_api_key",
        "langsmith_api_key",
    }
)


def redact_secrets(value: Any) -> Any:
    """Recursively redact secret-looking keys and string patterns."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if str(k).lower().replace("-", "_") in _REDACT_KEYS or any(
                s in str(k).lower() for s in ("api_key", "token", "password", "secret")
            ):
                out[k] = "***REDACTED***"
            else:
                out[k] = redact_secrets(v)
        return out
    if isinstance(value, list):
        return [redact_secrets(v) for v in value]
    if isinstance(value, str):
        redacted = value
        for pat in _SECRET_PATTERNS:
            redacted = pat.sub("***REDACTED***", redacted)
        return redacted
    return value


def _pack_dir() -> Path:
    from src.config import get_settings

    path = Path(get_settings().evidence_pack_dir).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def item_content_hashes(items: list[Any]) -> dict[str, str]:
    """Hash extracted item bodies by item_number (for T3 packs)."""
    hashes: dict[str, str] = {}
    for item in items:
        if hasattr(item, "item_number"):
            num = str(item.item_number)
            body = getattr(item, "content_text", "") or ""
            status = getattr(item, "status", "")
            status_val = status.value if hasattr(status, "value") else str(status)
            hashes[num] = content_hash({"status": status_val, "body": body[:2000]})
        elif isinstance(item, dict):
            num = str(item.get("item_number", "?"))
            hashes[num] = content_hash(
                {
                    "status": item.get("status", ""),
                    "body": str(item.get("content_text", ""))[:2000],
                }
            )
    return hashes


async def write_evidence_pack(
    *,
    task: str,
    trace_id: str = "",
    input_payload: Optional[dict[str, Any]] = None,
    status: str = "success",
    result: Optional[dict[str, Any]] = None,
    model_id: str = "",
    prompt_versions: Optional[dict[str, str]] = None,
    pipeline_version: str = "default",
    failure_type: Optional[str] = None,
    failure_modes: Optional[list[str]] = None,
    cost_usd: float = 0.0,
    latency_ms: float = 0.0,
    stages_used: Optional[list[str]] = None,
    extras: Optional[dict[str, Any]] = None,
    pack_id: Optional[str] = None,
) -> EvidencePackMeta:
    """Build, redact, write, and index an evidence pack. Returns meta."""
    pack_id = pack_id or str(uuid.uuid4())
    input_payload = input_payload or {}
    result = result or {}
    safe_input = redact_secrets(input_payload)
    safe_result = redact_secrets(result)
    safe_extras = redact_secrets(extras or {})

    input_hash = content_hash({"task": task, "input": safe_input, "pipeline_version": pipeline_version})
    body_for_hash = {
        "input_hash": input_hash,
        "status": status,
        "result": safe_result,
        "stages_used": stages_used or [],
        "extras": safe_extras,
    }
    c_hash = content_hash(body_for_hash)
    created_at = datetime.now(timezone.utc).isoformat()

    meta = EvidencePackMeta(
        pack_version="1",
        pack_id=pack_id,
        trace_id=trace_id,
        task=task,
        input_hash=input_hash,
        content_hash=c_hash,
        model_id=model_id,
        prompt_versions=prompt_versions or {},
        pipeline_version=pipeline_version,
        status=status,
        failure_type=failure_type,
        failure_modes=failure_modes or [],
        cost_usd=cost_usd,
        latency_ms=latency_ms,
        stages_used=stages_used or [],
        artifacts={},
        created_at=created_at,
        extras=safe_extras,
    )

    base = _pack_dir()
    task_dir = base / task
    task_dir.mkdir(parents=True, exist_ok=True)
    pack_path = task_dir / f"{pack_id}.json"
    result_path = task_dir / f"{pack_id}.result.json"

    # Write result artifact separately (also redacted)
    result_path.write_text(
        json.dumps(safe_result, indent=2, default=str),
        encoding="utf-8",
    )
    meta.artifacts = {
        "result_json": str(result_path.relative_to(base)),
        "pack_json": str(pack_path.relative_to(base)),
    }

    pack_path.write_text(
        json.dumps(meta.model_dump(), indent=2, default=str),
        encoding="utf-8",
    )

    # Index in DB (best-effort — pack files remain source of truth for files)
    try:
        from src.foundry.db import ensure_db_ready

        await ensure_db_ready()
        factory = get_session_factory()
        async with factory() as session:
            existing = await session.get(PackRow, pack_id)
            if existing is None:
                session.add(
                    PackRow(
                        pack_id=pack_id,
                        trace_id=trace_id,
                        task=task,
                        input_hash=input_hash,
                        content_hash=c_hash,
                        pipeline_version=pipeline_version,
                        status=status,
                        path=str(pack_path),
                        meta_json=json.dumps(meta.model_dump(), default=str),
                    )
                )
            else:
                existing.trace_id = trace_id
                existing.content_hash = c_hash
                existing.status = status
                existing.path = str(pack_path)
                existing.meta_json = json.dumps(meta.model_dump(), default=str)
            await session.commit()
    except Exception as e:
        logger.warning("pack_db_index_failed", pack_id=pack_id, error=str(e)[:200])

    get_foundry_metrics().inc_packs_written()
    logger.info(
        "evidence_pack_written",
        pack_id=pack_id,
        task=task,
        path=str(pack_path),
        content_hash=c_hash[:16],
    )
    return meta


async def get_pack(pack_id: str) -> Optional[tuple[EvidencePackMeta, str]]:
    """Load pack meta from DB (fallback to disk scan under pack dir)."""
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(PackRow, pack_id)
        if row is not None:
            try:
                data = json.loads(row.meta_json or "{}")
                return EvidencePackMeta.model_validate(data), row.path or ""
            except Exception:
                if row.path and Path(row.path).is_file():
                    data = json.loads(Path(row.path).read_text(encoding="utf-8"))
                    return EvidencePackMeta.model_validate(data), row.path
                return None

    # Disk fallback
    base = _pack_dir()
    for path in base.rglob(f"{pack_id}.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return EvidencePackMeta.model_validate(data), str(path)
        except Exception:
            continue
    return None


async def get_pack_by_input_hash(
    input_hash: str,
    pipeline_version: str = "default",
) -> Optional[tuple[EvidencePackMeta, str]]:
    """Lookup pack by input_hash + pipeline_version."""
    factory = get_session_factory()
    async with factory() as session:
        result = await session.scalars(
            select(PackRow)
            .where(
                PackRow.input_hash == input_hash,
                PackRow.pipeline_version == pipeline_version,
            )
            .order_by(PackRow.created_at.desc())
            .limit(1)
        )
        row = result.first()
        if row is None:
            return None
        try:
            data = json.loads(row.meta_json or "{}")
            return EvidencePackMeta.model_validate(data), row.path or ""
        except Exception:
            return None


async def write_task3_pack(
    result: Any,
    *,
    trace_id: str = "",
    model_id: str = "",
    pipeline_version: str = "sec-extract-1",
    input_payload: Optional[dict[str, Any]] = None,
) -> Optional[EvidencePackMeta]:
    """Write an evidence pack from a Task 3 ``ExtractionResult`` (best-effort)."""
    try:
        filing = getattr(result, "filing_metadata", None)
        proc = getattr(result, "processing_metadata", None)
        items = getattr(result, "items", []) or []

        cik = getattr(filing, "cik", "") if filing else ""
        accession = getattr(filing, "accession_number", "") if filing else ""
        stages = list(getattr(proc, "stages_used", []) or []) if proc else []
        cost = float(getattr(proc, "total_cost_usd", 0.0) or 0.0) if proc else 0.0
        latency = float(getattr(proc, "total_latency_ms", 0.0) or 0.0) if proc else 0.0
        completeness = float(getattr(proc, "extraction_completeness", 0.0) or 0.0) if proc else 0.0

        if completeness >= 0.9:
            status = "success"
        elif completeness > 0:
            status = "partial"
        else:
            status = "failed"

        # Prefer explicit input; else key by filing identity
        payload = input_payload or {
            "cik": cik,
            "accession_number": accession,
            "filing_url": getattr(filing, "filing_url", "") if filing else "",
        }

        result_dict: dict[str, Any]
        if hasattr(result, "model_dump"):
            # Avoid dumping huge content_text bodies into the pack result —
            # hashes + metadata are enough for provenance.
            result_dict = {
                "filing_metadata": filing.model_dump() if filing and hasattr(filing, "model_dump") else {},
                "item_count": len(items),
                "item_hashes": item_content_hashes(items),
                "processing_metadata": proc.model_dump() if proc and hasattr(proc, "model_dump") else {},
            }
        else:
            result_dict = {"raw": str(result)[:2000]}

        return await write_evidence_pack(
            task="task3_sec",
            trace_id=trace_id,
            input_payload=payload,
            status=status,
            result=result_dict,
            model_id=model_id,
            prompt_versions={"boundary_refine": "v4"},
            pipeline_version=pipeline_version,
            cost_usd=cost,
            latency_ms=latency,
            stages_used=stages,
            extras={
                "cik": cik,
                "accession_number": accession,
                "item_hashes": item_content_hashes(items),
                "pipeline_version": pipeline_version,
            },
        )
    except Exception as e:
        logger.warning("write_task3_pack_failed", error=str(e)[:200], trace_id=trace_id)
        return None


async def write_task1_pack(
    *,
    trace_id: str,
    skill_name: str,
    repo_url: str,
    branch: str,
    commit_sha: str,
    dry_run: bool,
    result_data: dict[str, Any],
    cost_usd: float = 0.0,
    latency_ms: float = 0.0,
    model_id: str = "",
    pipeline_version: str = "cicd-skill-1",
) -> Optional[EvidencePackMeta]:
    """Optional dual-write pack for Task 1 skill completion (best-effort)."""
    try:
        payload = {
            "skill_name": skill_name,
            "repo_url": repo_url,
            "branch": branch,
            "commit_sha": commit_sha,
            "dry_run": dry_run,
        }
        # Result may contain large logs — keep a redacted summary slice
        summary_only = {
            k: result_data.get(k)
            for k in (
                "skill",
                "status",
                "summary",
                "match_confidence",
                "language",
                "dry_run",
                "commit_sha",
                "repo_url",
                "branch",
            )
            if k in result_data
        }
        return await write_evidence_pack(
            task="task1_cicd",
            trace_id=trace_id,
            input_payload=payload,
            status="success",
            result=summary_only,
            model_id=model_id,
            prompt_versions={},
            pipeline_version=pipeline_version,
            cost_usd=cost_usd,
            latency_ms=latency_ms,
            stages_used=["skill_engine"],
            extras={"skill": skill_name, "dry_run": dry_run},
        )
    except Exception as e:
        logger.warning("write_task1_pack_failed", error=str(e)[:200], trace_id=trace_id)
        return None
