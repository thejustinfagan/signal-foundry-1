# Phase 4 Status — Hardening & Intake Expansion

**Branch:** `production-foundry`  
**Status:** Shipped  
**Date:** 2026-08-11  
**Baseline:** Phase 3 improve controller  

---

## What shipped

| Area | Module / change |
|------|-----------------|
| Auth | `src/foundry/auth.py` — `FOUNDRY_API_KEYS`; middleware on `/api/v1/foundry/*` (webhooks exempt) |
| Rate limit | `src/foundry/ratelimit.py` — memory + optional Redis token bucket; T3 fetcher uses it |
| Cache | `src/foundry/cache/redis_cache.py` — L2 for T1 skill cache; memory fallback |
| Redis bus | `bus/redis_streams.py` — XADD/XREADGROUP/XACK/XAUTOCLAIM harden |
| Prometheus | `prometheus_metrics.py` + `GET /metrics/prometheus` (JSON `/metrics` unchanged) |
| SEC watchlist | `intake/sec_watchlist.py` + `config/sec_watchlist.json` + CLI/API poll |
| Alert webhook | `intake/alert_webhook.py` + `POST /api/v1/foundry/webhooks/alert` |
| Dashboard | `dashboard.py` — `GET /foundry` HTML + `/api/v1/foundry/dashboard` |
| Daily budget | `FOUNDRY_DAILY_BUDGET_USD` kill-switch in `budgets.py` |
| Pack TTL | `FOUNDRY_PACK_TTL_DAYS` env (documented; retention hook optional) |
| Docker | Non-root user; compose redis profile |

### Config

| Variable | Default | Purpose |
|----------|---------|---------|
| `FOUNDRY_API_KEYS` | empty | Service keys; empty = open (dev) |
| `FOUNDRY_REDIS_URL` / `REDIS_URL` | empty | Bus / cache / rate limit |
| `FOUNDRY_SEC_RPS` | 8 | SEC token bucket rate |
| `FOUNDRY_WATCHLIST_PATH` | `config/sec_watchlist.json` | CIK watchlist |
| `FOUNDRY_ALERT_WEBHOOK_SECRET` | empty | Alert HMAC |
| `FOUNDRY_DAILY_BUDGET_USD` | 0 | Org daily kill-switch |
| `FOUNDRY_PACK_TTL_DAYS` | 0 | Retention (0=forever) |

### HTTP additions

| Endpoint | Notes |
|----------|-------|
| `GET /metrics/prometheus` | Scrape target |
| `GET /foundry` | Ops HTML |
| `GET /api/v1/foundry/dashboard` | Ops JSON |
| `POST /api/v1/foundry/webhooks/alert` | Generic alerts |
| `POST /api/v1/foundry/intake/sec-watchlist/poll` | On-demand poll |

### Tests

- `tests/test_foundry_auth.py`  
- `tests/test_foundry_ratelimit.py`  
- `tests/test_foundry_intake_phase4.py`  

---

## Success metrics checklist

| Metric | Status |
|--------|--------|
| Unauthenticated foundry admin rejected when keys set | Yes |
| Prometheus text scrapable | Yes |
| SEC watchlist + alert intake unit-tested | Yes |
| Rate limiter enforces caps in tests | Yes |
| Redis path optional; memory fallback | Yes |
| pytest green | Required |
| PHASE4_STATUS + SLO + PRODUCTION_FOUNDRY | Yes |
| Committed + pushed | Yes |

---

## Residual risks

- Multi-node SQLite is not HA — use Postgres URL when scaling API replicas.  
- Redis Streams nack requeue is claim-based (XAUTOCLAIM), not full dead-letter.  
- Pack TTL is env-documented; automated GC is a follow-up.  
- Browser pool isolation still single Chromium process per worker.  
