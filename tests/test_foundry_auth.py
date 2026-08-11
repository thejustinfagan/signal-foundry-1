"""Phase 4 auth: API keys for foundry admin routes."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from src.foundry.auth import (
    extract_api_key,
    key_matches,
    parse_api_keys,
    require_foundry_api_key,
)
from src.foundry.db import close_db, ensure_db_ready, reset_db_state
from src.foundry.metrics_export import get_foundry_metrics
from src.main import app


@pytest.fixture
async def auth_env(tmp_path, monkeypatch):
    db_path = tmp_path / "foundry.db"
    pack_dir = tmp_path / "packs"
    pack_dir.mkdir()
    url = f"sqlite+aiosqlite:///{db_path}"

    await close_db()
    reset_db_state()
    get_foundry_metrics().reset()

    import src.config as config_mod

    config_mod._settings = None
    from src.config import Settings

    settings = Settings(
        database_url=url,
        evidence_pack_dir=str(pack_dir),
        foundry_enable_jobs=True,
        foundry_api_keys="secret-key-one,secret-key-two",
    )
    monkeypatch.setattr(config_mod, "_settings", settings)
    monkeypatch.setattr(config_mod, "get_settings", lambda: settings)

    await ensure_db_ready(url)
    yield settings
    await close_db()
    reset_db_state()
    config_mod._settings = None
    get_foundry_metrics().reset()


class TestAuthHelpers:
    def test_parse_keys(self):
        assert parse_api_keys("a, b ,c") == {"a", "b", "c"}
        assert parse_api_keys("") == set()

    def test_key_matches(self):
        assert key_matches("a", {"a", "b"})
        assert not key_matches("x", {"a"})
        assert not key_matches(None, {"a"})


class TestFoundryAuthMiddleware:
    @pytest.mark.asyncio
    async def test_rejects_without_key(self, auth_env):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get("/api/v1/foundry/jobs")
            assert r.status_code == 401

            r2 = await client.post(
                "/api/v1/foundry/jobs",
                json={"task": "task1_cicd", "input": {"skill_name": "lint-and-test"}},
            )
            assert r2.status_code == 401

    @pytest.mark.asyncio
    async def test_accepts_bearer(self, auth_env):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get(
                "/api/v1/foundry/jobs",
                headers={"Authorization": "Bearer secret-key-one"},
            )
            assert r.status_code == 200

    @pytest.mark.asyncio
    async def test_accepts_x_api_key(self, auth_env):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get(
                "/api/v1/foundry/metrics",
                headers={"X-API-Key": "secret-key-two"},
            )
            assert r.status_code == 200

    @pytest.mark.asyncio
    async def test_webhook_path_exempt(self, auth_env):
        """GitHub webhook uses HMAC, not API keys — must not require FOUNDRY_API_KEYS."""
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # No secret configured on settings for GH — may 401 on HMAC or accept;
            # must not be 401 from FoundryAuthMiddleware alone when body empty
            r = await client.post(
                "/api/v1/foundry/webhooks/github",
                content=b"{}",
                headers={"Content-Type": "application/json"},
            )
            # Should be handled by webhook intake (not middleware 401 with API key message)
            assert r.status_code != 401 or "FOUNDRY_API_KEY" not in r.text

    @pytest.mark.asyncio
    async def test_open_when_keys_empty(self, tmp_path, monkeypatch):
        db_path = tmp_path / "f.db"
        pack = tmp_path / "p"
        pack.mkdir()
        url = f"sqlite+aiosqlite:///{db_path}"
        await close_db()
        reset_db_state()
        import src.config as config_mod

        config_mod._settings = None
        from src.config import Settings

        settings = Settings(
            database_url=url,
            evidence_pack_dir=str(pack),
            foundry_enable_jobs=True,
            foundry_api_keys="",
        )
        monkeypatch.setattr(config_mod, "_settings", settings)
        monkeypatch.setattr(config_mod, "get_settings", lambda: settings)
        await ensure_db_ready(url)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get("/api/v1/foundry/jobs")
            assert r.status_code == 200
        await close_db()
        reset_db_state()
        config_mod._settings = None
