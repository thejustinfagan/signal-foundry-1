# Phase 1 Status — Durable Spine

**Branch:** `production-foundry`  
**Status:** Shipped  
**Date:** 2026-08-11  
**Scope:** Jobs, SQLite persistence, evidence packs, readiness, T2 mid-loop budget, T3 v4 prompt load  

---

## What shipped

### Foundry package (`src/foundry/`)

| Module | Role |
|--------|------|
| `schemas.py` | `FoundryEvent`, `JobRecord`, `EvidencePackMeta`, `GateDecision`, `IdempotencyKey`, API request/response models |
| `idempotency.py` | `content_hash(payload) → sha256` |
| `db.py` | SQLAlchemy 2.x async engine (`sqlite+aiosqlite` default), `init_db` / `ensure_db_ready` |
| `models.py` | ORM: `runs`, `events`, `packs`, `cost_records`, `prompt_versions` |
| `jobs.py` | `create_job` / `get_job` / `get_job_by_trace` / `complete_job` / `fail_job` with input_hash + pipeline_version uniqueness |
| `packs.py` | Evidence pack v1 writer + secret redaction; `write_task3_pack` / `write_task1_pack` |
| `budgets.py` | Unified budget guard; clamps per-task caps with `Settings.max_cost_per_request_usd` |
| `metrics_export.py` | In-memory counters (jobs/packs/budget stops) |
| `health.py` | DB / pack dir / settings probes for `/ready` |
| `router.py` | FastAPI routes under `/api/v1/foundry/` |

### Config & deps

- `requirements.txt`: `sqlalchemy>=2.0`, `aiosqlite>=0.20.0`
- `Settings`: `database_url`, `evidence_pack_dir`, `foundry_enable_jobs` (env `FOUNDRY_JOBS`)
- `.env.example` documents `DATABASE_URL`, `EVIDENCE_PACK_DIR`, `FOUNDRY_JOBS`
- `.gitignore`: `data/`
- Lifespan creates data dirs + tables; mounts foundry router

### HTTP API

| Endpoint | Behavior |
|----------|----------|
| `GET /health` | Liveness (unchanged) |
| `GET /ready` | 200 ready / 503 not ready with probe reasons |
| `POST /api/v1/foundry/jobs` | Create job (idempotent on content hash + pipeline_version) |
| `GET /api/v1/foundry/jobs/{job_id}` | Status + summary |
| `GET /api/v1/foundry/jobs/by-trace/{trace_id}` | Lookup |
| `GET /api/v1/foundry/packs/{pack_id}` | Pack meta + path |
| `GET /api/v1/foundry/metrics` | In-memory foundry counters |

**Task engines stay sync by default.** Job API records/polls work; it does not execute T1/T2/T3 in Phase 1.

### Task integrations (surgical)

1. **Task 3** — after `extract_10k` finalizes, best-effort evidence pack (`stages_used`, item hashes, filing key).  
2. **Task 3** — `boundary_refine` prompt chain is now **v4 → v3 → v2 → v1**.  
3. **Task 2** — budget check after plan + each reactive LLM iteration → `partial` + `failure_modes=["budget_cap"]`.  
4. **Task 2** — `GET /status/{trace_id}` returns real job status when foundry jobs enabled and a job exists.  
5. **Task 1** — optional dual-write evidence pack on skill complete (best-effort; never fails the skill).

---

## How to run

```bash
# Install (includes new deps)
pip install -r requirements.txt

# Optional env (defaults are safe for local single-node)
export DATABASE_URL=sqlite+aiosqlite:///./data/foundry.db
export EVIDENCE_PACK_DIR=./data/packs
export FOUNDRY_JOBS=1
export MAX_COST_PER_REQUEST_USD=2.00

uvicorn src.main:app --reload --host 0.0.0.0 --port 8080

# Examples
curl -s localhost:8080/ready | jq .
curl -s -X POST localhost:8080/api/v1/foundry/jobs \
  -H 'Content-Type: application/json' \
  -d '{"task":"task3_sec","input":{"cik":"0000320193"},"pipeline_version":"sec-extract-1"}' | jq .
```

---

## Test results

```text
pytest tests/ -v
# 441 passed, 9 skipped
```

Coverage added/updated:

- `tests/test_foundry_phase1.py` — job lifecycle, idempotency, packs, redaction, budgets, `/ready`, job API
- `tests/test_api.py` — `/ready`, foundry job smoke
- `tests/test_task2_browser.py` — budget abort unit tests
- `tests/test_task3_sec.py` — v4 preferred when present; prompt loading compatible with v4 wording

---

## Residual risks

| Risk | Notes |
|------|-------|
| SQLite single-writer | Fine for single-node Phase 1; multi-worker needs Postgres (Phase 4) |
| Jobs do not execute tasks yet | Phase 2 worker + bus will dequeue and call engines |
| Pack disk growth | No retention/TTL yet; monitor `data/packs/` |
| T1 dual-write is fire-and-forget | In-process L1 cache remains primary for skill idempotency |
| Cost ledger still in-process | `cost_records` table exists but is not dual-written from `CostTracker` yet |
| Global budget ceiling | Applied via `foundry.budgets`; engines that bypass it still use their own checks |
| No Prometheus | `/metrics` remains session cost JSON; foundry counters are separate under `/api/v1/foundry/metrics` |
| Secret redaction is heuristic | Review packs if new secret formats appear |

---

## Recommended Phase 2 next steps

1. In-process / Redis-streams **EventBus** protocol  
2. **Worker** process that consumes jobs and invokes T1/T2/T3  
3. **Triage** + **publish gates** + outbox  
4. Optional dual-write of cost records; wire shared harness breakers  
5. Minimal CLI: `foundry jobs list|show`  

**Do not start Phase 2 until this Phase 1 exit is accepted and offline tests remain green.**

---

## Success criteria checklist

- [x] `pytest tests/ -v` passes  
- [x] Foundry package imports cleanly  
- [x] Job API create → get works (TestClient)  
- [x] Idempotency: same input_hash returns same job  
- [x] Evidence pack written for T3 path  
- [x] T2 budget mid-run stop unit-tested  
- [x] T3 v4 prompt load fixed + tested  
- [x] `/ready` endpoint works  
- [x] No regression in existing offline tests  
- [x] `PHASE1_STATUS.md` written  
- [x] Changes committed on `production-foundry` (push when green)  

---

*End of Phase 1 status. STOP — do not start Phase 2 without human approval.*
