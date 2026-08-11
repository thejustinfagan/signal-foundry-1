"""
Webhook delivery with retry/backoff helpers.
"""

from __future__ import annotations

import json
from typing import Any, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from src.shared.logger import get_logger

logger = get_logger("foundry.publish.webhook")


def deliver_webhook(
    url: str,
    payload: dict[str, Any],
    *,
    headers: Optional[dict[str, str]] = None,
    timeout_sec: float = 10.0,
    secret: str = "",
) -> tuple[bool, str, int]:
    """POST JSON payload to ``url``.

    Returns ``(ok, error_message, status_code)``.
    Uses stdlib urllib so tests can monkeypatch ``urlopen``.
    """
    if not url:
        return False, "webhook url empty", 0

    body = json.dumps(payload, default=str).encode("utf-8")
    hdrs = {
        "Content-Type": "application/json",
        "User-Agent": "signal-foundry-outbox/1.0",
        **(headers or {}),
    }
    if secret:
        import hashlib
        import hmac

        sig = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        hdrs["X-Foundry-Signature"] = f"sha256={sig}"

    req = Request(url, data=body, headers=hdrs, method="POST")
    try:
        with urlopen(req, timeout=timeout_sec) as resp:  # noqa: S310 — operator-configured URL
            code = getattr(resp, "status", None) or resp.getcode()
            if 200 <= int(code) < 300:
                return True, "", int(code)
            return False, f"http_{code}", int(code)
    except HTTPError as e:
        return False, f"http_{e.code}:{e.reason}", int(e.code)
    except URLError as e:
        return False, f"url_error:{e.reason}", 0
    except Exception as e:
        return False, f"error:{e}", 0


def backoff_seconds(attempt: int, *, base: float = 1.0, cap: float = 60.0) -> float:
    """Exponential backoff: base * 2^(attempt-1), capped."""
    if attempt <= 0:
        return 0.0
    return min(cap, base * (2 ** (attempt - 1)))
