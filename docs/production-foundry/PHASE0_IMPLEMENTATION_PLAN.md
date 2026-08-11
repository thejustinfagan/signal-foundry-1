# Phase 0 — Implementation Plan: Production Foundry

**Status:** Plan only — await human confirmation before significant code.  
**Branch:** `production-foundry`  
**Companion:** [`PHASE0_GAP_ANALYSIS.md`](./PHASE0_GAP_ANALYSIS.md), [`ARCHITECTURE_CURRENT.md`](./ARCHITECTURE_CURRENT.md)

---

## 0. Guiding principles (non-negotiable)

1. **Preserve eval-first culture** — every phase must keep or improve existing eval suites and offline tests.
2. **Rule-first / LLM only when needed** — platform layers stay deterministic; LLM remains inside task engines under budgets.
3. **Safety defaults** — dry-run, human gate for writes, drop-on-budget, least privilege.
4. **Surgical changes** — wrap task engines; do not rewrite PEOH / hybrid SEC / skill engine cores.
5. **Idempotency via content hashing** — jobs, evidence packs, publishes.
6. **Minimal new deps** — justify Redis/Postgres/SQLAlchemy; prefer stdlib + existing stack first.
7. **Observable by default** — every run has `trace_id`, cost ledger entry, structured `failure_type` / `failure_modes`.

---

## 1. Target architecture (to build toward)

```
                         ┌─────────────────────┐
                         │  Control Surface    │
                         │  CLI + Admin API    │
                         │  (optional UI)      │
                         └──────────┬──────────┘
                                    │
┌──────────────┐   events    ┌──────▼──────┐   jobs    ┌──────────────┐
│ Noise Intake │────────────►│  Event Bus  │──────────►│   Workers    │
│ adapters     │             │ Redis/PG    │           │  (api-split) │
└──────────────┘             └──────┬──────┘           └──────┬───────┘
                                    │                         │
                             ┌──────▼──────┐           ┌──────▼───────┐
                             │  Postgres / │◄──────────│ Orchestrator │
                             │  SQLite     │  state    │  DAG / gates │
                             └──────┬──────┘           └──────┬───────┘
                                    │                         │
                    ┌───────────────┼───────────────┐         │
                    │               │               │         │
             Evidence Packs   Cost Ledger    Prompt Registry  │
                    │               │               │         │
                    └───────────────┼───────────────┘         │
                                    │                         │
                             ┌──────▼──────┐           ┌──────▼───────┐
                             │  Publish    │◄──────────│ Task engines │
                             │  Outbox     │           │ T1 / T2 / T3 │
                             └──────┬──────┘           └──────────────┘
                                    │
                             ┌──────▼──────┐
                             │ Feedback    │
                             │ Controller  │
                             │ (evals/nightly/promote)
                             └─────────────┘
```

### Core loop mapping

| Stage | Module family | Phase |
|-------|---------------|-------|
| Noise Intake | `src/foundry/intake/` | 2–3 |
| Triage & Filter | `src/foundry/triage/` | 2 |
| Validate & Pack | `src/foundry/packs/` | 1–2 |
| Reconcile & Gate | `src/foundry/gates/` | 2 |
| Publish | `src/foundry/publish/` | 2–3 |
| Feedback Flywheel | `src/foundry/improve/` | 3–4 |
| Backbone + workers | `src/foundry/bus/`, `worker.py` | 1–2 |
| Control surface | `src/foundry/cli.py`, admin routes | 2–3 |

---

## 2. Phased roadmap overview

| Phase | Name | Theme | Est. effort* | Exit criterion |
|-------|------|-------|--------------|----------------|
| **1** | Durable spine | Jobs, evidence packs, SQLite, budget/readiness, T2 budget | 1–2 weeks | Async job create/status/result; packs on disk/DB; tests green |
| **2** | Event workers + gates | Bus abstraction, worker process, triage, publish outbox, CLI | 2–3 weeks | Worker consumes jobs; webhook stub; publish gated |
| **3** | Improvement controller | Nightly evals, failure collector, prompt registry, calibration store | 2–3 weeks | Nightly report artifact; promote path with human confirm |
| **4** | Hardening + intake expansion | Redis optional, multi-worker, Prometheus, GH/SEC adapters, HA | 2–4 weeks | HA-ready config; ≥2 live intake sources; SLOs |

\*Effort assumes one focused engineer familiar with the repo; adjust for review bandwidth.

**Do not start Phase 2 until Phase 1 exit criteria are met and eval smoke is green.**

---

## 3. Phase 1 — Durable spine (highest leverage)

### Goals

- Introduce a **foundry package** without breaking existing task HTTP APIs.
- Persist **runs** and **evidence packs** (SQLite OK).
- Real **job status** (replace Task 2 stub pattern for all tasks).
- **Hard budgets** on Task 2 + honor global Settings caps.
- **Deep readiness** and Prometheus-friendly metrics hooks.
- Fix known prompt-loader debt (T3 v4).

### New modules (create)

| Path | Responsibility |
|------|----------------|
| `src/foundry/__init__.py` | Package marker |
| `src/foundry/schemas.py` | `FoundryEvent`, `JobRecord`, `EvidencePackMeta`, `GateDecision`, `IdempotencyKey` |
| `src/foundry/db.py` | Async/sync SQLite (SQLAlchemy 2.x or stdlib `sqlite3` + thin DAO — prefer SQLAlchemy if multi-backend) |
| `src/foundry/models.py` | ORM: `runs`, `events`, `packs`, `cost_records`, `prompt_versions` (minimal columns Phase 1) |
| `src/foundry/jobs.py` | `create_job`, `get_job`, `complete_job`, `fail_job`, content-hash idempotency |
| `src/foundry/packs.py` | Build/write evidence packs (JSON + optional artifact dir) |
| `src/foundry/idempotency.py` | `content_hash(payload) → sha256` |
| `src/foundry/budgets.py` | Unified budget guard wrapping `CostTracker.check_request_budget` |
| `src/foundry/metrics_export.py` | Counters for jobs/cost/failures (in-memory → Prometheus text later) |
| `src/foundry/health.py` | Dependency probes for readiness |
| `tests/test_foundry_phase1.py` | Job lifecycle, pack hash, idempotency, budget helpers |

**Dependency decision (Phase 1):**

| Option | Pros | Cons | Recommendation |
|--------|------|------|----------------|
| stdlib `sqlite3` only | Zero dep | Manual migrations, weaker Postgres path | OK if schema tiny |
| `sqlalchemy` + `aiosqlite` | Portable to Postgres | One new dep | **Recommended** |
| Redis in Phase 1 | Shared cache | Ops complexity early | **Defer to Phase 4** unless multi-worker forced |

### File-level changes (modify)

| File | Change |
|------|--------|
| `requirements.txt` | Add `sqlalchemy>=2.0`, `aiosqlite` (if chosen); pin thoughtfully |
| `src/config.py` | `database_url`, `evidence_pack_dir`, `foundry_enable_jobs`, budget env already present — **wire** `max_cost_per_request_usd` |
| `.env.example` | Document `DATABASE_URL`, `EVIDENCE_PACK_DIR`, `FOUNDRY_JOBS=1` |
| `src/shared/cost_tracker.py` | Optional flush hook → DB; ensure thread-safety note/lock if multi-worker later |
| `src/main.py` | Lifespan: init DB; mount `foundry` router; `/ready` endpoint; keep `/health` as liveness |
| `src/task2_browser/agent.py` | Call `check_request_budget` each LLM iteration; on exceed → `partial` + `budget_cap` failure mode |
| `src/task2_browser/router.py` | Optional enqueue path; implement real `/status/{trace_id}` via job store when jobs enabled |
| `src/task1_cicd/skill_engine.py` | After success, write evidence pack; optional job record; keep in-process cache (document dual-write) |
| `src/task3_sec/pipeline.py` | Persist pack with `stages_used`, item hashes, `(cik, accession, pipeline_version)` key |
| `src/task3_sec/llm_refiner.py` | Fix loader: include `v4` in version chain for `boundary_refine` |
| `src/shared/harness.py` | Export a module-level breaker registry for LLM/GitHub/SEC (wire in Phase 1.5 or 2) |
| `Dockerfile` | Create pack dir; optional `FOUNDRY_*` env |
| `tests/test_api.py` | Cover `/ready`, job status endpoints |
| `tests/test_task2_browser.py` | Budget abort unit test (mock tracker) |
| `tests/test_task3_sec.py` | Prompt load asserts v4 preferred when present |

### Evidence pack schema (v1)

```json
{
  "pack_version": "1",
  "pack_id": "uuid",
  "trace_id": "...",
  "task": "task3_sec",
  "input_hash": "sha256...",
  "content_hash": "sha256...",
  "model_id": "...",
  "prompt_versions": {"boundary_refine": "v4"},
  "pipeline_version": "sec-extract-1",
  "status": "success|partial|failed",
  "failure_type": null,
  "failure_modes": [],
  "cost_usd": 0.0,
  "latency_ms": 0,
  "stages_used": ["rule_parse", "validate"],
  "artifacts": {"result_json": "relative/path"},
  "created_at": "ISO-8601"
}
```

### Phase 1 success metrics

| Metric | Target |
|--------|--------|
| Offline tests | `pytest tests/ -v` pass (incl. new foundry tests) |
| Lint | `ruff check src/ tests/` clean on touched code |
| Job API | Create → run → status → fetch pack for ≥1 task |
| Idempotency | Same `input_hash` + pipeline version returns cached job/result |
| Task 2 budget | Mid-run stop when cost > cap (unit-tested) |
| T3 prompt | `v4_boundary_refine` loaded when file present |
| Eval smoke | `python -m evals.task3.run_eval --skip-xbrl` still green (rule-only) |
| No secret leakage | packs redaction review for GH tokens / API keys |

### Phase 1 risks

| Risk | Mitigation |
|------|------------|
| SQLAlchemy scope creep | Minimal tables only; no multi-tenant yet |
| Breaking sync API latency | Jobs **opt-in** via header/flag; default keeps sync for demos |
| Pack disk growth | Retention env + size cap; store under `/var` or project `data/` gitignored |
| Dual cache T1 | Document in-process as L1; pack/DB as L2 truth |

---

## 4. Phase 2 — Event workers, triage, gates, publish

### Goals

- Swappable **EventBus** (in-process queue first; Redis Streams adapter stub).
- **Worker process** separate from API.
- **Triage** classifier (deterministic) before expensive work.
- **Gate** policies before publish.
- **Outbox** for webhooks / file publish.
- Minimal **CLI** control surface.

### New modules

| Path | Responsibility |
|------|----------------|
| `src/foundry/bus/protocol.py` | `EventBus` protocol: `publish`, `subscribe`, `ack`, `nack` |
| `src/foundry/bus/memory.py` | asyncio queue bus for single-node |
| `src/foundry/bus/redis_streams.py` | Stub or thin impl (optional Phase 2 end) |
| `src/foundry/bus/postgres_notify.py` | Optional alternative stub |
| `src/foundry/intake/base.py` | `IntakeAdapter` → normalized `FoundryEvent` |
| `src/foundry/intake/http_manual.py` | Existing API requests as intake (adapter) |
| `src/foundry/intake/github_webhook.py` | Verify signature; map push/PR → events |
| `src/foundry/triage.py` | Rules: drop noise, route task, estimate cost tier |
| `src/foundry/orchestrator.py` | Map event → job DAG steps; invoke T1/T2/T3 engines |
| `src/foundry/gates.py` | Quality/cost/idempotency/dry-run policies |
| `src/foundry/publish/outbox.py` | Transactional outbox rows |
| `src/foundry/publish/webhook.py` | Deliver webhooks with retry |
| `src/foundry/publish/filesystem.py` | Write final artifacts to configured dir |
| `src/foundry/cli.py` | `foundry jobs list|show|retry`, `foundry eval run`, `foundry health` |
| `src/worker.py` | Worker entrypoint loop |
| `tests/test_foundry_bus.py`, `test_foundry_gates.py`, `test_foundry_triage.py` | Coverage |

### File-level changes

| File | Change |
|------|--------|
| `src/main.py` | Mount intake webhooks under `/api/v1/foundry/...`; admin routes |
| `src/task1_cicd/router.py` | Optionally emit bus events on complete; keep sync path |
| `src/task2_browser/router.py` | Default async job for long tasks when `FOUNDRY_JOBS=1` |
| `src/task3_sec/router.py` | Same optional enqueue |
| `src/shared/harness.py` | Wire breakers into `llm_provider` / SEC fetcher / GitHub client |
| `src/llm_provider.py` | Check breaker before call; record failure/success |
| `src/task3_sec/fetcher.py` | Shared rate-limit token bucket interface (in-process Phase 2; Redis later) |
| `pyproject.toml` | Console script: `foundry = src.foundry.cli:main` |
| `Dockerfile` | Document multi-process: api vs worker CMDs (or compose file) |
| `docker-compose.yml` (**new, optional**) | `api`, `worker`, `db` (sqlite volume) |
| `docs/production-foundry/RUNBOOK.md` (**new**) | How to run worker + API |

### Gate policy (v1)

```
publish allowed iff:
  - status in {success, partial} per policy
  - task2: status != unverified for auto-chains (configurable)
  - cost_usd <= budget_cap
  - content_hash not already published (idempotent)
  - task1 write skills: dry_run=True OR explicit approval record exists
  - confidence >= task threshold (from calibration table or static default)
```

### Phase 2 success metrics

| Metric | Target |
|--------|--------|
| Worker processes job end-to-end offline with mocked engines | Pass |
| GitHub webhook signature reject on bad secret | Pass |
| Gate blocks dry_run=False release without approval | Pass |
| Outbox delivers or retries ≥3 with backoff | Pass |
| Existing evals unchanged or improved | Documented |
| API remains usable without worker (degraded sync mode) | Yes |

### Phase 2 risks

| Risk | Mitigation |
|------|------------|
| Webhook security | HMAC verify; no default open unauthenticated write |
| Redis premature | Memory bus first; Redis behind protocol |
| Orchestrator becomes second agent framework | Keep thin: call existing `run_skill` / `BrowserAgent.run` / `extract_10k` |
| Double execution | Idempotency keys + job unique constraint |

---

## 5. Phase 3 — Progressive Improvement Controller

### Goals

- Scheduled eval runs produce comparable reports.
- Production failures can become **proposed** eval cases.
- Prompt **registry** with active pointer + promotion record (human-confirmed).
- Confidence **calibration** log (predicted vs outcome).
- Cost/quality **reward signal** stored per run (for later selection).

### New modules

| Path | Responsibility |
|------|----------------|
| `src/foundry/improve/scheduler.py` | Cron-like or external cron entry `foundry improve run-nightly` |
| `src/foundry/improve/eval_runner.py` | Wrap `evals.taskN.run_eval` with unified report schema |
| `src/foundry/improve/failure_collector.py` | Persist failure signatures; propose eval cases under `evals/_inbox/` |
| `src/foundry/improve/prompt_registry.py` | DB + filesystem: active version, candidates, promotion log |
| `src/foundry/improve/promotion.py` | Compare A/B reports; require floors; **default HITL confirm** |
| `src/foundry/improve/calibration.py` | Store (confidence, outcome); suggest threshold deltas (do not auto-apply) |
| `src/foundry/improve/reward.py` | `score = success - λ·cost - μ·latency_norm` |
| `.github/workflows/nightly-evals.yml` (**new**) | Optional GHA: smoke evals on schedule / dispatch |
| `evals/_inbox/README.md` | Human review process for proposed cases |
| `prompts/REGISTRY.md` or DB table | Active pointers for T1/T2/T3 stems |
| `tests/test_foundry_improve.py` | Collector hash dedupe; promotion floor logic |

### File-level changes

| File | Change |
|------|--------|
| `evals/task1/run_eval.py` (et al.) | Optional emit unified `EvalReport` JSON schema for controller |
| `src/shared/evaluator.py` | Align `EvalMetrics` with report schema; optional LLM-judge **later** (not required Phase 3) |
| `src/task2_browser/planner.py` | Load active prompt version from registry if set, else filesystem fallback |
| `src/task3_sec/llm_refiner.py` | Same |
| `src/task1_cicd/skill_registry.py` | Same for skill_match / summary |
| `prompts/*/README.md` | Document promotion process; fix stale root `prompts/README.md` |
| `README.md` | Link Production Foundry flywheel section |

### Promotion policy (HITL-first)

```
promote candidate prompt P_new over P_active only if:
  1. eval suite success_rate(P_new) >= success_rate(P_active) - ε
  2. no critical regression on held-out tags (edge_case, grounding)
  3. avg_cost(P_new) <= avg_cost(P_active) * (1 + cost_slack)
  4. human operator confirms (CLI or admin API)
  5. audit row written (who, when, reports linked)
```

**Auto-promotion without human is Phase 4+ optional and off by default.**

### Phase 3 success metrics

| Metric | Target |
|--------|--------|
| Nightly (or GHA) report lands in `evals/*/results/` or artifact store | Yes |
| Failure → `_inbox` case with stable hash dedupe | Yes |
| Promotion blocked on synthetic regression fixture | Yes |
| Calibration report shows ECE or reliability bins for T3 confidences | Offline report exists |
| Existing eval case counts not reduced | T1≥8, T2≥46, T3≥37 |

### Phase 3 risks

| Risk | Mitigation |
|------|------------|
| Auto-write of eval_set.json corrupts golden set | Write to `_inbox` only; human merge |
| Prompt loader divergence | Single registry API used by all three tasks |
| Nightly cost blow-up | Smoke subset nightly; full matrix weekly |
| LLM-as-judge cost/noise | Keep deterministic scorers primary |

---

## 6. Phase 4 — Hardening & intake expansion

### Goals

- Multi-worker HA with Redis (cache + streams) and/or Postgres.
- Prometheus metrics, auth for unattended endpoints.
- Live intake adapters beyond manual HTTP.
- Stronger isolation notes / optional browser pool.
- Distributed SEC rate limit.

### New / expanded modules

| Path | Responsibility |
|------|----------------|
| `src/foundry/bus/redis_streams.py` | Production bus |
| `src/foundry/cache/redis_cache.py` | Replace T1 `_result_cache` L2 |
| `src/foundry/ratelimit.py` | Distributed token bucket |
| `src/foundry/auth.py` | Service API keys / webhook secrets |
| `src/foundry/intake/sec_watchlist.py` | Poll EDGAR for watched CIKs |
| `src/foundry/intake/alert_webhook.py` | Generic alert JSON schema |
| `src/foundry/intake/log_adapter.py` | Optional structured log ingest |
| `deploy/prometheus/` | Scrape config examples |
| `docs/production-foundry/SLO.md` | Latency/cost/quality SLOs |

### File-level changes

| File | Change |
|------|--------|
| `src/task1_cicd/skill_engine.py` | Redis-backed cache behind interface |
| `src/task3_sec/fetcher.py` | Use distributed limiter |
| `src/main.py` | Auth middleware for `/api/v1/foundry/*` and optionally task routes |
| `Dockerfile` | Non-root user; multi-stage optional |
| `zbpack.json` / deploy docs | Multi-service guidance |
| `src/config.py` | Redis URL, auth keys, watchlist paths |

### Phase 4 success metrics

| Metric | Target |
|--------|--------|
| Two API replicas + one worker share job state without split-brain | Yes |
| p95 job pickup latency under load test | Documented SLO |
| SEC multi-worker never exceeds 8–10 rps aggregate | Enforced |
| Unauthenticated webhook rejected | 401/403 |
| Cost / quality / latency dashboards from Prometheus | Scrapable metrics |
| At least 2 automated intake sources live | e.g. GH webhook + SEC watchlist |

---

## 7. Cross-cutting workstreams (all phases)

### 7.1 Budget enforcement matrix

| Location | Phase | Action |
|----------|-------|--------|
| `Settings.max_cost_per_request_usd` | 1 | Read and apply as global ceiling |
| `CostTracker.check_request_budget` | 1 | Call from T2 agent loop |
| T1 single-skill path | 1–2 | Optional pre-summary budget check |
| T3 pipeline | exists | Keep; unify via `foundry.budgets` |
| Worker-level daily budget | 2–4 | Kill switch when org spend exceeds day cap |

### 7.2 Observability

| Item | Phase |
|------|-------|
| `/health` liveness (shallow) | Keep |
| `/ready` deep probes | 1 |
| Persist cost records | 1 |
| Prometheus `/metrics` text (or dual path) | 2–4 — **caution:** existing `/metrics` is cost JSON; either version or add `/metrics/prometheus` |
| LangSmith remains optional | All |

### 7.3 Eval protection gates (every PR touching foundry)

```bash
pytest tests/ -v --cov=src --cov-report=term-missing
ruff check src/ tests/
# Smoke (when keys available in CI secrets):
# python -m evals.task1.run_eval --direct --skip-edge  # or minimal subset
```

Never merge platform work that drops offline coverage without explicit waiver.

### 7.4 API compatibility

- Keep existing task routes stable for demos and evals.
- Foundry routes under `/api/v1/foundry/...`.
- Feature flag `FOUNDRY_JOBS` defaults **off** until Phase 1 exit validated.

---

## 8. Concrete Phase 1 backlog (ready to execute after confirmation)

Ordered for a first implementation sprint:

1. **Scaffold** `src/foundry/` + schemas + content hash  
2. **DB** layer + `runs` / `packs` tables + migrations strategy (Alembic light or create_all for v1)  
3. **Job service** + API `POST /api/v1/foundry/jobs`, `GET .../jobs/{id}`  
4. **Evidence pack writer** invoked from T3 `extract_10k` (easiest structured output)  
5. **Wire T2 budget** mid-loop  
6. **`/ready`** endpoint  
7. **Fix T3 prompt v4 load**  
8. **Tests** + docs update in `docs/production-foundry/`  
9. **Optional:** dual-write cost records; T1 pack on skill complete  

**Out of Phase 1:** Redis, webhooks, nightly GHA, auto-promotion, social intake.

---

## 9. Dependency justification sheet

| Dependency | Phase | Why justified | Why not heavier |
|------------|-------|---------------|-----------------|
| SQLAlchemy + aiosqlite | 1 | Portable persistence | Avoid raw SQL sprawl |
| asyncpg / Postgres | 4 | Multi-worker truth store | SQLite enough single-node |
| redis | 2–4 | Streams + shared cache | Memory bus first |
| prometheus-client | 2–4 | Ops standard metrics | Custom counters until needed |
| alembic | 2+ | Migrations | create_all OK for prototype tables |
| celery/rq | — | **Avoid** initially | Simple asyncio worker + job table is enough |

**Prefer not to add:** Kafka, Temporal, full Airflow — too heavy for this codebase size unless scale demands.

---

## 10. Risk summary & residual unknowns

| Residual risk | Owner phase | Notes |
|---------------|-------------|-------|
| Task engines remain request-coupled | 1–2 | Adapter carefully |
| Char/4 token estimates | 2–4 | Improve when provider returns usage |
| Browser pool isolation | 4 | Product decision |
| Multi-tenant tenancy model | Later | Single-tenant foundry first |
| Social signal abuse / ToS | 4+ | Explicit adapters only |
| Auto-promotion quality | 3–4 | HITL default forever unless metrics exceptional |

**Unknowns to resolve during Phase 1 design review (with human):**

1. SQLite path vs Postgres-from-day-one for your deploy target (Zeabur volume vs managed DB)?  
2. Jobs default on or off for public demo to preserve latency UX?  
3. Is GitHub App required or is PAT + webhook enough for v1 intake?  
4. Prometheus collision with existing `/metrics` JSON — rename preference?  

---

## 11. Success definition for “Production Foundry MVP”

The system is an MVP production foundry when:

1. **Intake → job → pack → gate → publish** works for at least one automated source + three task engines.  
2. **Every published artifact** has content hash, trace_id, cost, prompt/model versions.  
3. **Budgets can stop work** (all tasks).  
4. **Failures feed** a reviewable eval inbox; **nightly smoke** detects regressions.  
5. **Prompt promotion** is auditable and gated.  
6. **Offline tests + core evals** are not worse than baseline.  
7. **Dry-run / write safety** remains default for T1.  

---

## 12. Stop point (Phase 0)

This plan is complete for human confirmation.

**Next step after approval:** execute **Phase 1 backlog §8** only — scaffold `src/foundry/`, persistence, jobs, packs, T2 budget, `/ready`, T3 v4 loader fix — then re-evaluate before Phase 2.

---

*End of Phase 0 implementation plan. No significant production implementation code written in Phase 0.*
