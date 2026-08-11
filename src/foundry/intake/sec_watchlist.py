"""
SEC EDGAR watchlist poller — poll submissions for watched CIKs → Foundry jobs.

Does not download full 10-Ks in the poller; enqueues task3_sec jobs for the
worker. Offline unit tests mock the HTTP submissions JSON.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx

from src.foundry.intake.base import IntakeResult
from src.foundry.schemas import FoundryEvent
from src.shared.logger import get_logger

logger = get_logger("foundry.intake.sec_watchlist")

DEFAULT_WATCHLIST_PATH = Path("config/sec_watchlist.json")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def load_watchlist(path: str | Path) -> list[dict[str, Any]]:
    """Load watchlist JSON: list of {cik, ticker?, label?} or {ciks: [...]}."""
    p = Path(path)
    if not p.is_file():
        return []
    data = json.loads(p.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        items = data.get("ciks") or data.get("watchlist") or data.get("companies") or []
        if isinstance(items, list) and items and isinstance(items[0], str):
            return [{"cik": c} for c in items]
        if isinstance(items, list):
            return [x for x in items if isinstance(x, dict)]
        return []
    if isinstance(data, list):
        out = []
        for x in data:
            if isinstance(x, str):
                out.append({"cik": x})
            elif isinstance(x, dict):
                out.append(x)
        return out
    return []


def normalize_cik(cik: str) -> str:
    digits = "".join(ch for ch in str(cik) if ch.isdigit())
    return digits.zfill(10) if digits else ""


def parse_recent_10k_accessions(
    submissions: dict[str, Any],
    *,
    limit: int = 3,
) -> list[dict[str, str]]:
    """Extract recent 10-K / 10-K/A accession numbers from SEC submissions JSON."""
    recent = (submissions.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    accessions = recent.get("accessionNumber") or []
    dates = recent.get("filingDate") or []
    primary = recent.get("primaryDocument") or []
    out: list[dict[str, str]] = []
    for i, form in enumerate(forms):
        if str(form).upper() not in ("10-K", "10-K/A"):
            continue
        acc = accessions[i] if i < len(accessions) else ""
        if not acc:
            continue
        out.append(
            {
                "form": str(form),
                "accession": str(acc),
                "filing_date": str(dates[i]) if i < len(dates) else "",
                "primary_document": str(primary[i]) if i < len(primary) else "",
            }
        )
        if len(out) >= limit:
            break
    return out


class SecWatchlistIntake:
    """Poll EDGAR submissions API for watched CIKs."""

    def __init__(
        self,
        *,
        watchlist_path: str | Path = DEFAULT_WATCHLIST_PATH,
        user_agent: str = "signal-foundry/1.0 (signal-foundry@example.com)",
        seen: Optional[set[str]] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.watchlist_path = Path(watchlist_path)
        self.user_agent = user_agent
        self.seen = seen if seen is not None else set()
        self._client = http_client

    async def _get_json(self, url: str) -> dict[str, Any]:
        headers = {"User-Agent": self.user_agent, "Accept": "application/json"}
        if self._client is not None:
            resp = await self._client.get(url, headers=headers)
            # Support plain mocks that only implement .json() / .status_code
            status = getattr(resp, "status_code", 200)
            if status and int(status) >= 400:
                raise httpx.HTTPStatusError(
                    f"HTTP {status}",
                    request=getattr(resp, "request", None),  # type: ignore[arg-type]
                    response=resp,  # type: ignore[arg-type]
                )
            data = resp.json()
            return data if isinstance(data, dict) else {}
        async with httpx.AsyncClient(timeout=30.0, headers=headers) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, dict) else {}

    async def poll_cik(
        self,
        cik: str,
        *,
        ticker: str = "",
        limit: int = 1,
    ) -> list[FoundryEvent]:
        """Fetch submissions and emit events for unseen 10-K accessions."""
        cik_n = normalize_cik(cik)
        if not cik_n:
            return []
        url = f"https://data.sec.gov/submissions/CIK{cik_n}.json"
        try:
            data = await self._get_json(url)
        except Exception as e:
            logger.warning("sec_watchlist_fetch_failed", cik=cik_n, error=str(e)[:160])
            return []

        events: list[FoundryEvent] = []
        for filing in parse_recent_10k_accessions(data, limit=limit):
            key = f"{cik_n}:{filing['accession']}"
            if key in self.seen:
                continue
            self.seen.add(key)
            events.append(
                FoundryEvent(
                    event_type="sec.10k.detected",
                    source="sec_watchlist",
                    payload={
                        "task": "task3_sec",
                        "cik": cik_n,
                        "ticker": ticker or data.get("tickers", [""])[0]
                        if isinstance(data.get("tickers"), list) and data.get("tickers")
                        else ticker,
                        "accession": filing["accession"],
                        "form": filing["form"],
                        "filing_date": filing["filing_date"],
                        "pipeline_version": "sec-extract-1",
                    },
                    trace_id=key,
                    occurred_at=_utcnow(),
                )
            )
        return events

    async def poll_all(self, *, limit_per_cik: int = 1) -> IntakeResult:
        """Poll entire watchlist; return IntakeResult with events."""
        items = load_watchlist(self.watchlist_path)
        events: list[FoundryEvent] = []
        for item in items:
            cik = str(item.get("cik") or item.get("CIK") or "")
            ticker = str(item.get("ticker") or "")
            events.extend(await self.poll_cik(cik, ticker=ticker, limit=limit_per_cik))
        return IntakeResult(
            accepted=True,
            events=events,
            status_code=200,
            meta={"watchlist_path": str(self.watchlist_path), "items": len(items)},
        )


async def enqueue_watchlist_jobs(
    *,
    watchlist_path: Optional[str] = None,
    limit_per_cik: int = 1,
) -> dict[str, Any]:
    """Poll watchlist and create pending jobs (used by CLI / cron)."""
    from src.config import get_settings
    from src.foundry.bus import get_event_bus
    from src.foundry.jobs import create_job

    settings = get_settings()
    path = watchlist_path or getattr(settings, "foundry_watchlist_path", "") or str(
        DEFAULT_WATCHLIST_PATH
    )
    intake = SecWatchlistIntake(
        watchlist_path=path,
        user_agent=settings.sec_user_agent,
    )
    result = await intake.poll_all(limit_per_cik=limit_per_cik)
    created: list[str] = []
    for event in result.events:
        payload = dict(event.payload or {})
        task = str(payload.pop("task", "task3_sec"))
        pipeline = str(payload.pop("pipeline_version", "sec-extract-1"))
        record, was_created = await create_job(
            task=task,
            input_payload=payload,
            pipeline_version=pipeline,
            trace_id=event.trace_id,
            status="pending",
        )
        created.append(record.job_id)
        if was_created:
            try:
                bus = get_event_bus()
                await bus.publish(
                    settings.foundry_topic,
                    {"job_id": record.job_id, "task": task, "source": "sec_watchlist"},
                )
            except Exception as e:
                logger.warning("sec_watchlist_bus_failed", error=str(e)[:120])
    return {
        "ok": True,
        "events": len(result.events),
        "jobs": created,
        "meta": result.meta,
    }
