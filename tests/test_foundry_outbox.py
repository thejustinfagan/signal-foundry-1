"""Outbox enqueue + retry/backoff tests."""

from __future__ import annotations

import pytest

from src.foundry.db import close_db, ensure_db_ready, reset_db_state
from src.foundry.metrics_export import get_foundry_metrics
from src.foundry.publish.outbox import (
    OUTBOX_DEAD,
    OUTBOX_DELIVERED,
    OUTBOX_PENDING,
    enqueue_outbox,
    process_outbox_once,
)
from src.foundry.publish.webhook import backoff_seconds


@pytest.fixture
async def foundry_tmp(tmp_path, monkeypatch):
    db_path = tmp_path / "foundry.db"
    pack_dir = tmp_path / "packs"
    pack_dir.mkdir()
    pub_dir = tmp_path / "published"
    pub_dir.mkdir()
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
        foundry_publish_dir=str(pub_dir),
    )
    monkeypatch.setattr(config_mod, "_settings", settings)
    monkeypatch.setattr(config_mod, "get_settings", lambda: settings)

    await ensure_db_ready(url)
    yield {"db": url, "packs": pack_dir, "pub": pub_dir, "settings": settings}

    await close_db()
    reset_db_state()
    config_mod._settings = None
    get_foundry_metrics().reset()


def test_backoff_grows():
    assert backoff_seconds(1) == 1.0
    assert backoff_seconds(2) == 2.0
    assert backoff_seconds(3) == 4.0
    assert backoff_seconds(10, cap=60) == 60.0


@pytest.mark.asyncio
async def test_outbox_filesystem_deliver(foundry_tmp):
    rec = await enqueue_outbox(
        job_id="j1",
        channel="filesystem",
        payload={"hello": "world"},
        content_hash="ch1",
        target=str(foundry_tmp["pub"]),
        max_attempts=3,
    )
    out = await process_outbox_once(outbox_id=rec.outbox_id, publish_dir=str(foundry_tmp["pub"]))
    assert out is not None
    assert out.status == OUTBOX_DELIVERED
    assert out.attempts == 1


@pytest.mark.asyncio
async def test_outbox_retry_then_dead(foundry_tmp):
    fails = {"n": 0}

    def bad_deliver(url, payload, secret=""):
        fails["n"] += 1
        return False, "boom", 500

    rec = await enqueue_outbox(
        job_id="j2",
        channel="webhook",
        payload={"x": 1},
        content_hash="ch2",
        target="http://example.invalid/hook",
        max_attempts=3,
    )

    # Attempt 1 — fail, stay pending
    out = await process_outbox_once(outbox_id=rec.outbox_id, deliver_fn=bad_deliver)
    assert out is not None
    assert out.status == OUTBOX_PENDING
    assert out.attempts == 1

    # Force next_attempt_at to past by reprocessing with same id (status pending)
    # process_outbox_once with outbox_id ignores next_attempt_at when id given
    out = await process_outbox_once(outbox_id=rec.outbox_id, deliver_fn=bad_deliver)
    assert out.attempts == 2
    assert out.status == OUTBOX_PENDING

    out = await process_outbox_once(outbox_id=rec.outbox_id, deliver_fn=bad_deliver)
    assert out.attempts == 3
    assert out.status == OUTBOX_DEAD
    assert fails["n"] == 3
