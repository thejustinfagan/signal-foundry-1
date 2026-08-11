"""
Content hashing for jobs, evidence packs, and publish idempotency.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def content_hash(payload: Any) -> str:
    """Return a stable SHA-256 hex digest for ``payload``.

    Dicts are serialized with sorted keys; non-JSON types fall back to ``repr``.
    """
    try:
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        raw = repr(payload)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def make_idempotency_key(input_hash: str, pipeline_version: str = "default") -> str:
    """Compose a human-readable idempotency key from hash + pipeline version."""
    return f"{pipeline_version}:{input_hash}"
