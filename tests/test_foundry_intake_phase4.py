"""Phase 4 intake: SEC watchlist + alert webhook."""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient, Response

from src.foundry.db import close_db, ensure_db_ready, reset_db_state
from src.foundry.intake.alert_webhook import (
    AlertWebhookIntake,
    normalize_alert_body,
    verify_alert_signature,
)
from src.foundry.intake.sec_watchlist import (
    SecWatchlistIntake,
    load_watchlist,
    normalize_cik,
    parse_recent_10k_accessions,
)
from src.foundry.metrics_export import get_foundry_metrics
from src.main import app


SAMPLE_SUBMISSIONS = {
    "tickers": ["TSLA"],
    "filings": {
        "recent": {
            "form": ["10-K", "8-K", "10-Q"],
            "accessionNumber": ["0000950170-24-000001", "0000950170-24-000002", "0000950170-24-000003"],
            "filingDate": ["2024-01-29", "2024-02-01", "2024-03-01"],
            "primaryDocument": ["tsla-20231231.htm", "a.htm", "b.htm"],
        }
    },
}


@pytest.fixture
async def foundry_tmp(tmp_path, monkeypatch):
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
        foundry_api_keys="",
        foundry_alert_webhook_secret="alert-secret",
    )
    monkeypatch.setattr(config_mod, "_settings", settings)
    monkeypatch.setattr(config_mod, "get_settings", lambda: settings)
    await ensure_db_ready(url)
    yield {"tmp": tmp_path, "settings": settings}
    await close_db()
    reset_db_state()
    config_mod._settings = None
    get_foundry_metrics().reset()


class TestSecWatchlist:
    def test_normalize_cik(self):
        assert normalize_cik("320193") == "0000320193"
        assert normalize_cik("0001318605") == "0001318605"

    def test_load_watchlist(self, tmp_path):
        p = tmp_path / "w.json"
        p.write_text(json.dumps({"watchlist": [{"cik": "320193", "ticker": "AAPL"}]}))
        items = load_watchlist(p)
        assert len(items) == 1
        assert items[0]["ticker"] == "AAPL"

    def test_parse_recent_10k(self):
        rows = parse_recent_10k_accessions(SAMPLE_SUBMISSIONS, limit=5)
        assert len(rows) == 1
        assert rows[0]["form"] == "10-K"
        assert "0000950170" in rows[0]["accession"]

    @pytest.mark.asyncio
    async def test_poll_cik_with_mock_client(self, foundry_tmp):
        class FakeResp:
            status_code = 200

            def json(self):
                return SAMPLE_SUBMISSIONS

        class FakeClient:
            async def get(self, url, headers=None):
                return FakeResp()

        intake = SecWatchlistIntake(
            watchlist_path=foundry_tmp["tmp"] / "empty.json",
            http_client=FakeClient(),
        )
        events = await intake.poll_cik("1318605", ticker="TSLA", limit=1)
        assert len(events) == 1
        assert events[0].payload["cik"] == "0001318605"
        assert events[0].payload["accession"]
        # Dedupe via seen set
        events2 = await intake.poll_cik("1318605", ticker="TSLA", limit=1)
        assert events2 == []


class TestAlertWebhook:
    def test_verify_signature(self):
        body = b'{"title":"x"}'
        secret = "s3cret"
        sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        assert verify_alert_signature(body, f"sha256={sig}", secret)
        assert not verify_alert_signature(body, "sha256=deadbeef", secret)

    def test_normalize_sec_hint(self):
        p = normalize_alert_body({"cik": "0000320193", "title": "new 10-K"})
        assert p["task"] == "task3_sec"
        assert p["cik"] == "0000320193"

    def test_normalize_browser_hint(self):
        p = normalize_alert_body(
            {"url": "https://example.com", "task_description": "get price"}
        )
        assert p["task"] == "task2_browser"

    @pytest.mark.asyncio
    async def test_adapt_rejects_bad_sig(self):
        intake = AlertWebhookIntake(webhook_secret="abc")
        result = await intake.adapt(
            b'{"title":"t"}',
            headers={"x-foundry-signature": "sha256=00"},
        )
        assert result.accepted is False
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_adapt_accepts_valid(self):
        body = b'{"skill_name":"lint-and-test","repo":"o/r","source":"ci"}'
        secret = "abc"
        sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        intake = AlertWebhookIntake(webhook_secret=secret)
        result = await intake.adapt(
            body,
            headers={"x-foundry-signature": f"sha256={sig}"},
        )
        assert result.accepted is True
        assert len(result.events) == 1
        assert result.events[0].payload["task"] == "task1_cicd"

    @pytest.mark.asyncio
    async def test_http_alert_webhook(self, foundry_tmp):
        body = json.dumps(
            {
                "source": "test",
                "severity": "error",
                "skill_name": "lint-and-test",
                "repo": "acme/demo",
                "owner": "acme",
            }
        ).encode()
        secret = "alert-secret"
        sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.post(
                "/api/v1/foundry/webhooks/alert",
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "X-Foundry-Signature": f"sha256={sig}",
                },
            )
            assert r.status_code == 200
            data = r.json()
            assert data["ok"] is True
            assert data["jobs"]
