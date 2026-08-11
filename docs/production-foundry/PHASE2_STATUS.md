# Phase 2 Status — Event Workers, Triage, Gates, Publish

**Branch:** `production-foundry`  
**Status:** Shipped  
**Date:** 2026-08-11  
**Baseline:** Phase 1 durable spine (jobs, SQLite, packs, `/ready`, T2 budget, T3 v4)  
**Scope:** EventBus, worker process, triage, publish gates, outbox, CLI, GitHub webhook HMAC  

---

## What shipped

### New modules (`src/foundry/`)

| Module | Role |
|--------|------|
| `bus/protocol.py` | `EventBus` protocol: publish / subscribe / ack / nack |
| `bus/memory.py` | In-process asyncio queue (default single-node bus) |
| `bus/redis_streams.py` | Optional Redis Streams adapter (fails closed without URL/package) |
| `intake/base.py` | `IntakeAdapter` → `FoundryEvent` |
| `intake/http_manual.py` | Manual API / job-create as intake |
| `intake/github_webhook.py` | HMAC SHA-256 verify; push/PR → task1 events |
| `triage.py` | Deterministic drop / route / cost-tier classifier |
| `orchestrator.py` | Thin wrap: invoke `run_skill` / `BrowserAgent.run` / `extract_10k` |
| `gates.py` | Publish gate policy v1 (status, cost, idempotency, dry-run, T2 unverified) |
| `publish/outbox.py` | Transactional outbox rows + retry/dead-letter |
| `publish/webhook.py` | Outbound webhook POST + exponential backoff helper |
| `publish/filesystem.py` | Write gated artifacts to `FOUNDRY_PUBLISH_DIR` |
| `cli.py` | `foundry jobs list\|show\|retry`, `health`, `worker once`, `outbox list` |
| `src/worker.py` | Worker entrypoint: claim → triage → orchestrate → pack → gate → outbox |

### Model / job lifecycle extensions

- `runs.input_json` — worker re-execution payload  
- `runs.worker_id` / `runs.claimed_at` — claim metadata  
- `outbox` table — pending / delivered / dead publish rows  
- `claim_next_job`, `list_jobs`, `retry_job`, `get_job_input`, `mark_job_skipped`  

### Config (env)

| Variable | Default | Purpose |
|----------|---------|---------|
| `FOUNDRY_BUS` | `memory` | `memory` \| `redis` |
| `FOUNDRY_REDIS_URL` | empty | Redis Streams (optional) |
| `FOUNDRY_WORKER_POLL_INTERVAL` | `1.0` | Idle poll seconds |
| `FOUNDRY_GITHUB_WEBHOOK_SECRET` | empty | Inbound HMAC; when set, bad sig → 401 |
| `FOUNDRY_WEBHOOK_URL` | empty | Outbound publish webhook |
| `FOUNDRY_WEBHOOK_SECRET` | empty | Outbound `X-Foundry-Signature` |
| `FOUNDRY_PUBLISH_DIR` | `./data/published` | Filesystem outbox target |
| `FOUNDRY_OUTBOX_MAX_ATTEMPTS` | `3` | Retries then dead |
| `FOUNDRY_BLOCK_UNVERIFIED_TASK2` | `true` | Gate policy |

### HTTP API additions

| Endpoint | Behavior |
|----------|----------|
| `GET /api/v1/foundry/jobs` | List jobs |
| `POST /api/v1/foundry/jobs/{id}/retry` | Re-queue pending |
| `GET /api/v1/foundry/outbox` | Outbox status |
| `POST /api/v1/foundry/webhooks/github` | GitHub intake + HMAC |

**API remains usable without a worker** — jobs stay `pending`; sync T1/T2/T3 routes unchanged.

### Gate policy (v1)

Publish allowed iff:

1. status ∈ {success, partial}  
2. task2: not `unverified` when `FOUNDRY_BLOCK_UNVERIFIED_TASK2`  
3. `cost_usd <= max_cost_per_request_usd`  
4. `content_hash` not already delivered in outbox  
5. task1 write skills (`build-and-release`…): `dry_run=True` **or** explicit approval  
6. confidence ≥ static threshold (defaults 0.0 until Phase 3 calibration)

### Optional harness wiring

- `get_circuit_breaker(name)` registry on `src/shared/harness.py`  
- `get_llm()` checks `llm:{provider}` breaker before constructing clients  

### Packaging / ops

- Console script: `foundry = src.foundry.cli:main` (`pyproject.toml`)  
- `Dockerfile` documents API vs worker  
- `docker-compose.yml` — `api` + `worker` + shared volume  
- `.env.example` documents Phase 2 vars  
- `docs/production-foundry/RUNBOOK.md`  

---

## How to run

```bash
# API (sync task APIs + job create; no worker required)
export FOUNDRY_JOBS=1
uvicorn src.main:app --reload --host 0.0.0.0 --port 8080

# Worker (separate process)
python -m src.worker
# or one-shot (great for tests/cron)
python -m src.foundry.cli worker once
# or: foundry worker once   # after pip install -e .

# CLI
python -m src.foundry.cli jobs list
python -m src.foundry.cli jobs show <job_id>
python -m src.foundry.cli jobs retry <job_id>
python -m src.foundry.cli health
python -m src.foundry.cli outbox list

# Create job then process
curl -s -X POST localhost:8080/api/v1/foundry/jobs \
  -H 'Content-Type: application/json' \
  -d '{"task":"task3_sec","input":{"cik":"0000320193","skip_llm":true},"pipeline_version":"sec-extract-1"}'
python -m src.foundry.cli worker once
```

Docker Compose:

```bash
docker compose up --build
# worker processes pending jobs against shared data volume
```

---

## Test results

```text
.venv/bin/python -m pytest tests/ -v
# 476 passed, 9 skipped
```

Phase 2 coverage:

| File | Focus |
|------|--------|
| `tests/test_foundry_bus.py` | memory bus publish/ack/nack; redis stub |
| `tests/test_foundry_gates.py` | dry-run write block, cost, unverified, idempotency |
| `tests/test_foundry_triage.py` | drop ping, route SEC/browser/GH |
| `tests/test_foundry_worker.py` | E2E with mocked engines; gate block; triage drop |
| `tests/test_foundry_outbox.py` | filesystem deliver; ≥3 retries → dead |
| `tests/test_foundry_webhook.py` | bad HMAC reject; valid push accept |

---

## Success criteria checklist

- [x] Worker processes job end-to-end offline with mocked engines  
- [x] GitHub webhook signature reject on bad secret  
- [x] Gate blocks dry_run=False release without approval  
- [x] Outbox delivers or retries ≥3 with backoff (unit-tested)  
- [x] Offline tests green: 476 passed, 9 skipped  
- [x] API usable without worker (sync degraded mode)  
- [x] `PHASE2_STATUS.md` + `RUNBOOK.md` written  
- [x] No T1/T2/T3 engine rewrites (orchestrator wraps only)  

---

## Residual risks

| Risk | Notes |
|------|-------|
| SQLite single-writer | API + one worker OK; multi-worker needs Postgres (Phase 4) |
| Memory bus not durable | Job rows in SQLite are durable; bus is notify-only |
| Redis adapter thin | Real multi-consumer XAUTOCLAIM is Phase 4 |
| Cost dual-write incomplete | `cost_records` table still not fully flushed from CostTracker |
| Webhook secret empty | Local dev accepts unsigned GH payloads; set secret in prod |
| Orchestrator import cost | Real engine path pulls Playwright/SEC stack on first use |
| No progressive improvement | Phase 3 only |

---

## Explicitly out of scope (do not start)

- Progressive Improvement Controller (nightly evals, prompt promotion)  
- Multi-tenant auth  
- Kafka / Temporal  
- Full social intake  
- HA Redis/Postgres multi-worker  

**STOP after Phase 2.** Phase 3 requires a separate human approval.

---

*End of Phase 2 status.*
