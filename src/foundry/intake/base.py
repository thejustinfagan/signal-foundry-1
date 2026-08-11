"""
IntakeAdapter base: raw external input → normalized FoundryEvent.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional

from src.foundry.schemas import FoundryEvent


@dataclass
class IntakeResult:
    """Outcome of adapting an external signal."""

    events: list[FoundryEvent] = field(default_factory=list)
    accepted: bool = True
    error: str = ""
    status_code: int = 200
    meta: dict[str, Any] = field(default_factory=dict)


class IntakeAdapter(ABC):
    """Convert source-specific payloads into FoundryEvent envelopes."""

    name: str = "base"

    @abstractmethod
    async def adapt(
        self,
        raw: Any,
        *,
        headers: Optional[dict[str, str]] = None,
        trace_id: str = "",
    ) -> IntakeResult:
        """Normalize raw input into zero or more FoundryEvents."""
        ...
