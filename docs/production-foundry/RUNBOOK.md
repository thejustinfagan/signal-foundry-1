# Production Foundry Runbook

**Audience:** operators running API + worker on a single node (or multi-worker + Redis)  
**Branch/stack:** Phases 1–4 (spine, workers, improve, hardening/intake)  

---

## 1. Processes

| Process | Entry | Role |
|---------|-------|------|
| **API** | `uvicorn src.main:app --host 0.0.0.0 --port 8080` | Sync T1/T2/T3 HTTP, job create/status, webhooks, `/ready` |
| **Worker** | `python -m src.worker` | Claim pending jobs → triage → engines → packs → gates → outbox |
| **Improve** | `python -m src.foundry.cli improve run-nightly` | Offline smoke reports, calibration, inbox status (cron/GHA) |

The API **does not require** a worker. Without a worker:

- Sync task endpoints still execute engines immediately.  
- `POST /api/v1/foundry/jobs` records `pending` jobs that sit until a worker claims them.

### One-shot worker (CI / debug)

```bash
python -m src.foundry.cli worker once
# or
python -m src.worker --once
```

### Docker Compose

```bash
docker compose up --build
# api :8080, worker loops, shared volume foundry-data
```

---

## 2. Environment (minimum)

```bash
export DATABASE_URL=sqlite+aiosqlite:///./data/foundry.db
export EVIDENCE_PACK_DIR=./data/packs
export FOUNDRY_PUBLISH_DIR=./data/published
export FOUNDRY_JOBS=1
export FOUNDRY_BUS=memory
export MAX_COST_PER_REQUEST_USD=2.00
# Production GitHub intake:
export FOUNDRY_GITHUB_WEBHOOK_SECRET=whsec_...
```

Optional outbound publish:

```bash
export FOUNDRY_WEBHOOK_URL=https://hooks.example.com/foundry
export FOUNDRY_WEBHOOK_SECRET=outbound-secret
```

LLM / GitHub / SEC keys remain the same as the main app (see `.env.example`).

---

## 3. Health

| Probe | Meaning |
|-------|---------|
| `GET /health` | Liveness — process up |
| `GET /ready` | DB connect + pack dir writable + settings |
| `python -m src.foundry.cli health` | Same readiness JSON; exit 1 if not ready |

---

## 4. Job lifecycle

```
pending  --claim-->  running  --complete-->  success|partial
                         \--fail-->  failed
                         \--triage drop-->  cancelled
```

Idempotency: unique `(input_hash, pipeline_version)` — duplicate create returns existing job.

```bash
# List / show / retry
python -m src.foundry.cli jobs list --status pending
python -m src.foundry.cli jobs show <job_id> --with-input
python -m src.foundry.cli jobs retry <job_id>
```

HTTP:

- `POST /api/v1/foundry/jobs`  
- `GET /api/v1/foundry/jobs/{id}`  
- `POST /api/v1/foundry/jobs/{id}/retry`  
- `GET /api/v1/foundry/packs/{pack_id}`  

---

## 4b. Improvement controller (Phase 3)

```bash
# Offline nightly smoke (no LLM keys) — writes unified reports + inbox status
python -m src.foundry.cli improve run-nightly --mode smoke

python -m src.foundry.cli improve status
python -m src.foundry.cli improve list-inbox
python -m src.foundry.cli improve calibrate --task task3_sec

# HITL prompt promotion (auto-promote is OFF)
python -m src.foundry.cli improve promote \
  --task task3_sec --stem boundary_refine \
  --from-version v3 --to-version v4 \
  --active-report path/to/active.json \
  --candidate-report path/to/candidate.json \
  --confirmed-by you@example.com --confirm
```

- Failures propose cases under `evals/_inbox/` only — **never** auto-mutate golden sets.  
- GHA: `.github/workflows/nightly-evals.yml`  
- Details: `docs/production-foundry/PHASE3_STATUS.md`, `prompts/REGISTRY.md`

---

## 4c. Phase 4 ops (auth, metrics, intake)

```bash
# Protect foundry admin routes (webhooks still use their own HMAC secrets)
export FOUNDRY_API_KEYS=long-random-key

# Prometheus scrape (JSON /metrics unchanged)
curl -s localhost:8080/metrics/prometheus | head

# Ops dashboard
open http://localhost:8080/foundry

# Alert webhook (optional HMAC)
# POST /api/v1/foundry/webhooks/alert  with X-Foundry-Signature: sha256=...

# SEC watchlist poll → task3 jobs
python -m src.foundry.cli intake sec-watchlist
# or POST /api/v1/foundry/intake/sec-watchlist/poll

# Optional Redis multi-worker
export FOUNDRY_BUS=redis
export FOUNDRY_REDIS_URL=redis://localhost:6379/0
# docker compose --profile redis up
```

SLOs: [`SLO.md`](./SLO.md). Summary: [`PRODUCTION_FOUNDRY.md`](./PRODUCTION_FOUNDRY.md).

---

## 5. GitHub webhooks

1. Set `FOUNDRY_GITHUB_WEBHOOK_SECRET` to the same secret as the GitHub App/webhook.  
2. Point webhook at `https://<host>/api/v1/foundry/webhooks/github`.  
3. Events: `push`, `pull_request` (opened/synchronize/reopened) map to **task1** with `dry_run=True`.  
4. `ping` is accepted and triaged as drop (no job).  
5. Invalid / missing `X-Hub-Signature-256` → **401** when secret is configured.

---

## 6. Publish path

After a successful engine run:

1. Evidence pack written under `EVIDENCE_PACK_DIR`.  
2. **Gate** evaluates policy (see PHASE2_STATUS).  
3. On pass → outbox row(s) for filesystem and/or webhook.  
4. Immediate first delivery attempt; failures retry with exponential backoff up to `FOUNDRY_OUTBOX_MAX_ATTEMPTS` then `dead`.

```bash
python -m src.foundry.cli outbox list --status pending
curl -s localhost:8080/api/v1/foundry/outbox | jq .
```

Gate blocks (work still completes; only publish is skipped):

- Task1 `build-and-release` with `dry_run=false` and no approval  
- Task2 `unverified` (when blocking enabled)  
- Cost over budget  
- Duplicate `content_hash` already delivered  

To approve a write skill for publish, include in job input:

```json
{"skill_name":"build-and-release","dry_run":false,"approved":true, ...}
```

---

## 7. Safety defaults

| Default | Value |
|---------|--------|
| Task1 skill dry_run | `true` unless payload says otherwise |
| GitHub intake dry_run | always `true` |
| Task2 headless | `true` |
| Budget ceiling | `MAX_COST_PER_REQUEST_USD` |
| Build/release without approval | **gate blocks publish** |

Never set `dry_run=false` for release skills in automated chains without an approval record.

---

## 8. Failure playbook

| Symptom | Check |
|---------|--------|
| Jobs stuck `pending` | Is worker running? `jobs list --status pending` |
| Jobs stuck `running` | Crashed mid-job → `jobs retry <id>` |
| Gate always blocks | Inspect `gate_reasons` in worker logs / result; cost, dry_run, unverified |
| Outbox `dead` | Fix target URL/dir; re-enqueue by re-running job or new outbox row |
| Webhook 401 | Secret mismatch or non-`sha256=` header |
| `/ready` 503 | DB path parent missing; pack dir not writable |
| SQLite lock | Only one writer; avoid multi-worker on SQLite |

---

## 9. Local smoke (offline)

```bash
.venv/bin/python -m pytest tests/test_foundry_bus.py tests/test_foundry_gates.py \
  tests/test_foundry_triage.py tests/test_foundry_worker.py \
  tests/test_foundry_outbox.py tests/test_foundry_webhook.py -v
```

Full suite:

```bash
.venv/bin/python -m pytest tests/ -v
```

---

## 10. What not to run yet

- Phase 3 improvement controller / nightly promote  
- Multi-tenant auth  
- Production Redis multi-consumer without Postgres job store  

See `PHASE2_STATUS.md` for residual risks and Phase 3 boundary.
