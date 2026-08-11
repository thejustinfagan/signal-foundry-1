"""
Service API key auth for unattended Foundry admin/write endpoints.

When ``FOUNDRY_API_KEYS`` is empty, auth is **disabled** (dev-friendly default).
When configured, requests to protected routes must present a matching key via:
  - ``Authorization: Bearer <key>``
  - ``X-API-Key: <key>``
"""

from __future__ import annotations

import hmac
import secrets
from typing import Optional

from fastapi import HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from src.shared.logger import get_logger

logger = get_logger("foundry.auth")

# Paths under /api/v1/foundry that remain public when keys are configured
PUBLIC_PREFIXES = (
    "/api/v1/foundry/webhooks/",  # webhooks use their own HMAC secrets
)

# Read-only paths that still require auth when keys configured
# (jobs list is considered admin)
PROTECTED_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def parse_api_keys(raw: str) -> set[str]:
    """Parse comma/space/newline-separated API keys; drop empties."""
    if not raw:
        return set()
    parts: list[str] = []
    for chunk in raw.replace("\n", ",").replace(" ", ",").split(","):
        k = chunk.strip()
        if k:
            parts.append(k)
    return set(parts)


def get_configured_keys() -> set[str]:
    try:
        from src.config import get_settings

        raw = getattr(get_settings(), "foundry_api_keys", "") or ""
        return parse_api_keys(str(raw))
    except Exception:
        return set()


def extract_api_key(request: Request) -> Optional[str]:
    """Pull API key from Authorization Bearer or X-API-Key header."""
    auth = request.headers.get("authorization") or request.headers.get("Authorization")
    if auth:
        parts = auth.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip()
        # raw token without scheme
        if len(parts) == 1:
            return parts[0].strip()
    xkey = request.headers.get("x-api-key") or request.headers.get("X-API-Key")
    if xkey:
        return xkey.strip()
    return None


def key_matches(provided: Optional[str], allowed: set[str]) -> bool:
    if not provided or not allowed:
        return False
    for k in allowed:
        if hmac.compare_digest(provided, k):
            return True
    return False


def is_public_foundry_path(path: str) -> bool:
    for p in PUBLIC_PREFIXES:
        if path.startswith(p):
            return True
    return False


def require_foundry_api_key(request: Request) -> None:
    """Raise 401 if keys are configured and request is unauthorized.

    No-op when FOUNDRY_API_KEYS is empty.
    """
    allowed = get_configured_keys()
    if not allowed:
        return
    path = request.url.path
    if is_public_foundry_path(path):
        return
    provided = extract_api_key(request)
    if key_matches(provided, allowed):
        return
    logger.warning("foundry_auth_rejected", path=path, method=request.method)
    raise HTTPException(
        status_code=401,
        detail="Unauthorized. Provide Authorization: Bearer <FOUNDRY_API_KEY> or X-API-Key.",
        headers={"WWW-Authenticate": "Bearer"},
    )


class FoundryAuthMiddleware(BaseHTTPMiddleware):
    """Middleware protecting ``/api/v1/foundry/*`` when API keys are set.

    Webhook paths under ``/webhooks/`` are exempt (use HMAC instead).
    """

    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path
        if not path.startswith("/api/v1/foundry"):
            return await call_next(request)
        if is_public_foundry_path(path):
            return await call_next(request)

        allowed = get_configured_keys()
        if not allowed:
            return await call_next(request)

        provided = extract_api_key(request)
        if key_matches(provided, allowed):
            return await call_next(request)

        logger.warning("foundry_auth_rejected", path=path, method=request.method)
        return JSONResponse(
            status_code=401,
            content={
                "detail": "Unauthorized. Provide Authorization: Bearer <FOUNDRY_API_KEY> or X-API-Key.",
            },
            headers={"WWW-Authenticate": "Bearer"},
        )


def generate_api_key() -> str:
    """Generate a high-entropy service key (ops helper)."""
    return secrets.token_urlsafe(32)
