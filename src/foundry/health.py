"""
Dependency probes for readiness (``GET /ready``).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from src.shared.logger import get_logger

logger = get_logger("foundry.health")


async def probe_database(database_url: str | None = None) -> dict[str, Any]:
    """Probe DB connectivity with a trivial SELECT 1."""
    try:
        from sqlalchemy import text

        from src.foundry.db import get_engine

        engine = get_engine(database_url)
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return {"ok": True, "detail": "connected"}
    except Exception as e:
        logger.warning("ready_db_probe_failed", error=str(e)[:200])
        return {"ok": False, "detail": str(e)[:200]}


def probe_pack_dir(pack_dir: str | None = None) -> dict[str, Any]:
    """Probe evidence pack directory is writable."""
    try:
        if pack_dir is None:
            from src.config import get_settings

            pack_dir = get_settings().evidence_pack_dir
        path = Path(pack_dir).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".ready_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return {"ok": True, "detail": str(path.resolve())}
    except Exception as e:
        logger.warning("ready_pack_dir_probe_failed", error=str(e)[:200])
        return {"ok": False, "detail": str(e)[:200]}


def probe_settings() -> dict[str, Any]:
    """Confirm settings singleton loads."""
    try:
        from src.config import get_settings

        settings = get_settings()
        return {
            "ok": True,
            "detail": {
                "environment": settings.environment,
                "foundry_enable_jobs": settings.foundry_enable_jobs,
                "database_url_set": bool(settings.database_url),
            },
        }
    except Exception as e:
        return {"ok": False, "detail": str(e)[:200]}


async def check_readiness() -> dict[str, Any]:
    """Run all readiness probes and return structured result.

    Returns dict with ``ready: bool`` and per-probe results. HTTP layer maps
    ready → 200, not ready → 503.
    """
    from src.config import get_settings

    settings = get_settings()
    probes = {
        "settings": probe_settings(),
        "database": await probe_database(settings.database_url),
        "pack_dir": probe_pack_dir(settings.evidence_pack_dir),
    }
    ready = all(p.get("ok") for p in probes.values())
    reasons = [name for name, p in probes.items() if not p.get("ok")]
    return {
        "ready": ready,
        "status": "ready" if ready else "not_ready",
        "probes": probes,
        "reasons": reasons,
        "pid": os.getpid(),
    }
