"""
Prompt registry — active pointers + filesystem fallback.

Source of truth for prompt *files* remains ``prompts/<task>/vN_stem.txt``.
DB rows track which version is **active** for a stem and promotion history.

Loaders should call ``resolve_prompt_text(task, stem)`` which:
1. Looks up active version in DB (if any and file exists)
2. Else falls back to highest version on disk (existing behaviour)
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select, update

from src.foundry.db import ensure_db_ready, get_session_factory
from src.foundry.models import PromptVersionRow
from src.shared.logger import get_logger

logger = get_logger("foundry.improve.prompt_registry")

_REPO_ROOT = Path(__file__).resolve().parents[3]
PROMPTS_ROOT = _REPO_ROOT / "prompts"

# Map task name → prompts subdirectory
TASK_PROMPT_DIRS: dict[str, str] = {
    "task1_cicd": "cicd",
    "task1": "cicd",
    "cicd": "cicd",
    "task2_browser": "browser_agent",
    "task2": "browser_agent",
    "browser": "browser_agent",
    "task3_sec": "sec_extraction",
    "task3": "sec_extraction",
    "sec": "sec_extraction",
}

_VERSION_FILE_RE = re.compile(r"^(v\d+)_(.+)\.txt$", re.IGNORECASE)


def prompts_dir_for_task(task: str) -> Path:
    """Return filesystem directory for a task's versioned prompts."""
    key = (task or "").strip().lower()
    sub = TASK_PROMPT_DIRS.get(key, key)
    return PROMPTS_ROOT / sub


def list_versions_on_disk(task: str, stem: str) -> list[tuple[str, Path]]:
    """List (version, path) pairs for ``vN_stem.txt`` sorted newest first."""
    d = prompts_dir_for_task(task)
    if not d.is_dir():
        return []
    found: list[tuple[str, Path, int]] = []
    for p in d.glob(f"v*_{stem}.txt"):
        m = _VERSION_FILE_RE.match(p.name)
        if not m:
            continue
        ver, file_stem = m.group(1).lower(), m.group(2)
        if file_stem != stem:
            continue
        try:
            n = int(ver[1:])
        except ValueError:
            continue
        found.append((ver, p, n))
    found.sort(key=lambda x: x[2], reverse=True)
    return [(v, p) for v, p, _ in found]


def content_hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_prompt_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def load_latest_from_disk(task: str, stem: str) -> tuple[str, str, Path | None]:
    """Filesystem fallback: highest version wins.

    Returns (text, version, path). Empty text if missing.
    """
    versions = list_versions_on_disk(task, stem)
    if not versions:
        return "", "", None
    ver, path = versions[0]
    text = load_prompt_file(path)
    return text, ver, path


async def get_active_version(task: str, stem: str) -> Optional[dict[str, Any]]:
    """Return active registry row as dict, or None."""
    await ensure_db_ready()
    factory = get_session_factory()
    async with factory() as session:
        row = (
            await session.execute(
                select(PromptVersionRow).where(
                    PromptVersionRow.task == task,
                    PromptVersionRow.stem == stem,
                    PromptVersionRow.is_active == 1,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return {
            "id": row.id,
            "stem": row.stem,
            "version": row.version,
            "task": row.task,
            "path": row.path,
            "content_hash": row.content_hash,
            "is_active": bool(row.is_active),
        }


async def set_active_version(
    task: str,
    stem: str,
    version: str,
    *,
    path: str = "",
    content_hash: str = "",
) -> dict[str, Any]:
    """Mark ``version`` active for stem; deactivate previous actives.

    Does **not** write promotion audit — callers use ``promotion.confirm_promotion``.
    """
    await ensure_db_ready()
    if not path:
        d = prompts_dir_for_task(task)
        candidate = d / f"{version}_{stem}.txt"
        if candidate.is_file():
            path = str(candidate)
            if not content_hash:
                content_hash = content_hash_text(load_prompt_file(candidate))

    factory = get_session_factory()
    async with factory() as session:
        await session.execute(
            update(PromptVersionRow)
            .where(
                PromptVersionRow.task == task,
                PromptVersionRow.stem == stem,
                PromptVersionRow.is_active == 1,
            )
            .values(is_active=0)
        )
        # Upsert-ish: find existing version row
        existing = (
            await session.execute(
                select(PromptVersionRow).where(
                    PromptVersionRow.task == task,
                    PromptVersionRow.stem == stem,
                    PromptVersionRow.version == version,
                )
            )
        ).scalar_one_or_none()
        if existing:
            existing.is_active = 1
            if path:
                existing.path = path
            if content_hash:
                existing.content_hash = content_hash
            row = existing
        else:
            row = PromptVersionRow(
                stem=stem,
                version=version,
                task=task,
                is_active=1,
                path=path or "",
                content_hash=content_hash or "",
            )
            session.add(row)
        await session.commit()
        await session.refresh(row)
        logger.info(
            "prompt_active_set",
            task=task,
            stem=stem,
            version=version,
            path=path,
        )
        return {
            "stem": stem,
            "version": version,
            "task": task,
            "path": row.path,
            "is_active": True,
        }


async def resolve_prompt_text(
    task: str,
    stem: str,
    *,
    fallback_versions: Optional[tuple[str, ...]] = None,
) -> tuple[str, str]:
    """Resolve prompt text + version label.

    Prefer DB active pointer when the file still exists; else disk latest
    (or explicit fallback_versions chain like (\"v4\",\"v3\",\"v2\")).
    """
    active = await get_active_version(task, stem)
    if active and active.get("version"):
        ver = str(active["version"])
        path_s = active.get("path") or ""
        path = Path(path_s) if path_s else prompts_dir_for_task(task) / f"{ver}_{stem}.txt"
        if path.is_file():
            text = load_prompt_file(path)
            if text:
                return text, ver

    if fallback_versions:
        d = prompts_dir_for_task(task)
        for ver in fallback_versions:
            path = d / f"{ver}_{stem}.txt"
            text = load_prompt_file(path)
            if text:
                return text, ver

    text, ver, _ = load_latest_from_disk(task, stem)
    return text, ver


def resolve_prompt_text_sync(
    task: str,
    stem: str,
    *,
    fallback_versions: Optional[tuple[str, ...]] = None,
) -> tuple[str, str]:
    """Sync filesystem-only resolution (safe at import time; no DB).

    Used by module-level prompt constants. Registry active pointer is applied
    at call time via ``resolve_prompt_text`` when async context is available.
    """
    if fallback_versions:
        d = prompts_dir_for_task(task)
        for ver in fallback_versions:
            path = d / f"{ver}_{stem}.txt"
            text = load_prompt_file(path)
            if text:
                return text, ver
    text, ver, _ = load_latest_from_disk(task, stem)
    return text, ver


async def list_registry(task: Optional[str] = None) -> list[dict[str, Any]]:
    """List all prompt_versions rows (optionally filter by task)."""
    await ensure_db_ready()
    factory = get_session_factory()
    async with factory() as session:
        q = select(PromptVersionRow).order_by(PromptVersionRow.task, PromptVersionRow.stem)
        if task:
            q = q.where(PromptVersionRow.task == task)
        rows = (await session.execute(q)).scalars().all()
        return [
            {
                "id": r.id,
                "task": r.task,
                "stem": r.stem,
                "version": r.version,
                "is_active": bool(r.is_active),
                "path": r.path,
                "content_hash": r.content_hash,
            }
            for r in rows
        ]
