"""
Filesystem publish: write final artifacts to a configured directory.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from src.shared.logger import get_logger

logger = get_logger("foundry.publish.fs")


def publish_to_filesystem(
    payload: dict[str, Any],
    *,
    directory: str | Path,
    filename: Optional[str] = None,
    job_id: str = "",
    content_hash: str = "",
) -> tuple[bool, str, str]:
    """Write ``payload`` as JSON under ``directory``.

    Returns ``(ok, path_or_error, error_message)``.
    """
    try:
        base = Path(directory).expanduser()
        base.mkdir(parents=True, exist_ok=True)
        name = filename or f"{job_id or 'job'}_{content_hash[:12] or 'out'}.json"
        # sanitize
        name = name.replace("/", "_").replace("..", "_")
        path = base / name
        path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        logger.info("filesystem_publish_ok", path=str(path), job_id=job_id)
        return True, str(path), ""
    except Exception as e:
        logger.warning("filesystem_publish_failed", error=str(e)[:200])
        return False, "", str(e)[:300]
