"""GitHub webhook HMAC signature verification tests."""

from __future__ import annotations

import hashlib
import hmac
import json

import httpx
import pytest

from src.foundry.db import close_db, ensure_db_ready, reset_db_state
from src.foundry.intake.github_webhook import GitHubWebhookIntake, verify_github_signature
from src.foundry.metrics_export import get_foundry_metrics
from src.main import app


def _sign(body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def test_verify_github_signature_ok():
    body = b'{"zen":"x"}'
    secret = "s3cret"
    assert verify_github_signature(body, _sign(body, secret), secret) is True


def test_verify_github_signature_bad():
    body = b'{"zen":"x"}'
    assert verify_github_signature(body, "sha256=deadbeef", "s3cret") is False


def test_verify_github_signature_missing_secret():
    body = b"{}"
    assert verify_github_signature(body, _sign(body, "x"), "") is False


@pytest.mark.asyncio
async def test_intake_rejects_bad_signature():
    intake = GitHubWebhookIntake(webhook_secret="correct-secret")
    body = json.dumps({"zen": "hello"}).encode("utf-8")
    result = await intake.adapt(
        body,
        headers={
            "x-github-event": "ping",
            "x-hub-signature-256": "sha256=00" * 32,
        },
    )
    assert result.accepted is False
    assert result.status_code == 401


@pytest.mark.asyncio
async def test_intake_accepts_valid_push():
    secret = "whsec"
    payload = {
        "ref": "refs/heads/main",
        "repository": {
            "full_name": "acme/demo",
            "clone_url": "https://github.com/acme/demo.git",
        },
        "commits": [],
    }
    body = json.dumps(payload).encode("utf-8")
    intake = GitHubWebhookIntake(webhook_secret=secret)
    result = await intake.adapt(
        body,
        headers={
            "x-github-event": "push",
            "x-github-delivery": "deliv-1",
            "x-hub-signature-256": _sign(body, secret),
        },
    )
    assert result.accepted is True
    assert len(result.events) == 1
    ev = result.events[0]
    assert ev.payload["task"] == "task1_cicd"
    assert ev.payload["dry_run"] is True
    assert "acme/demo" in ev.payload["repo_url"] or ev.payload["repo_url"].endswith("demo.git")


@pytest.fixture
async def client(tmp_path, monkeypatch):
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
        foundry_github_webhook_secret="test-secret",
    )
    monkeypatch.setattr(config_mod, "_settings", settings)
    monkeypatch.setattr(config_mod, "get_settings", lambda: settings)
    await ensure_db_ready(url)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c

    await close_db()
    reset_db_state()
    config_mod._settings = None
    get_foundry_metrics().reset()


@pytest.mark.asyncio
async def test_http_webhook_rejects_bad_signature(client):
    body = b'{"ref":"refs/heads/main","repository":{"full_name":"a/b","clone_url":"https://github.com/a/b.git"},"commits":[]}'
    resp = await client.post(
        "/api/v1/foundry/webhooks/github",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "push",
            "X-Hub-Signature-256": "sha256=" + ("ab" * 32),
        },
    )
    assert resp.status_code == 401
    assert resp.json().get("ok") is False


@pytest.mark.asyncio
async def test_http_webhook_accepts_valid_signature(client):
    payload = {
        "ref": "refs/heads/main",
        "repository": {"full_name": "a/b", "clone_url": "https://github.com/a/b.git"},
        "commits": [],
    }
    body = json.dumps(payload).encode("utf-8")
    resp = await client.post(
        "/api/v1/foundry/webhooks/github",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "push",
            "X-GitHub-Delivery": "d-99",
            "X-Hub-Signature-256": _sign(body, "test-secret"),
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert len(data["jobs"]) >= 1
