# Phase 0 — Gap Analysis: Signal Foundry → Production Foundry

**Branch:** `production-foundry`  
**Repo:** `thejustinfagan/signal-foundry-1` (fork of `tychen5/signal-foundry`)  
**Date:** 2026-08-10  
**Scope:** Analysis only. No production implementation in this phase.

**Companion docs:**
- [`ARCHITECTURE_CURRENT.md`](./ARCHITECTURE_CURRENT.md) — map of what exists today  
- [`PHASE0_IMPLEMENTATION_PLAN.md`](./PHASE0_IMPLEMENTATION_PLAN.md) — prioritized phases 1–4

---

## 1. Executive framing

Signal Foundry is a **sophisticated evaluation-first prototype**: three strong task engines, shared cost/tracing/error hygiene, and solid offline tests. It is **not** yet an unattended production foundry that continuously ingests heterogeneous noise, forges grounded outputs under budgets, and improves itself overnight.

The target core loop:

```
Noise Intake → Triage & Filter → Validate & Pack → Reconcile & Gate → Publish → Feedback Flywheel
```

Today the system is primarily:

```
HTTP request → Task pipeline (sync/SSE) → JSON response → (optional LangSmith + /metrics)
```

**Strategic read:** Keep the task engines and eval culture. Build the **platform spine** (events, state, workers, gates, flywheel) around them with surgical adapters — do not rewrite the PEOH agent or hybrid SEC pipeline from scratch.

---

## 2. Target architecture vs current state (summary matrix)

| Target component | Target intent | Current state | Gap severity |
|------------------|---------------|---------------|--------------|
| **Event-driven backbone** | Durable streams, swappable bus, clear event schema | Request + SSE only; no Redis/Postgres events | **Critical** |
| **State & persistence** | Postgres/SQLite; versioned evidence packs; reconciliation | In-process caches + local SEC disk; no run ledger | **Critical** |
| **Progressive Improvement Controller** | Nightly evals, prompt promotion, failure collector, calibration, cost/quality reward | Manual CLI evals + human prompt files | **Critical** |
| **Orchestration** | DAG workflows, safe parallelism, resume/cancel | Imperative per-task asyncio; LangGraph unused | **High** |
| **Production hardening** | Workers, wired circuit breakers, readiness, hard budget stop | Docker demo; shallow health; partial budgets; harness unused | **High** |
| **Control surface** | CLI + ops dashboard | Jinja demo UIs + OpenAPI; no admin/CLI | **Medium** |
| **Noise intake (heterogeneous)** | Alerts, filings, pages, logs, agent outputs, social | Three typed HTTP APIs only | **High** |
| **Triage / filter** | Cheap deterministic pre-filter before LLM | Per-task heuristics (fast-path, rule-first) — not unified | **Medium** |
| **Validate & pack** | Evidence packs with hashes, provenance | Strong per-task schemas; no durable pack store | **High** |
| **Reconcile & gate** | Publish only if quality/cost/idempotency pass | Inline validation; no publish gate / outbox | **High** |
| **Publish** | Webhooks, topics, versioned artifacts | HTTP response body only | **Critical** |
| **Feedback flywheel** | Failures → evals → promote | Manual (eval growth is human) | **Critical** |

---

## 3. What is already strong (assets to preserve)

### 3.1 Evaluation-first culture

| Asset | Evidence |
|-------|----------|
| Live eval CLI modules | `evals/task1/run_eval.py` (8 cases), `task2` (46), `task3` (37) |
| Deterministic scoring | Status, skill match, dry-run safety, grounding strings, item coverage/char_range |
| Offline unit suite | `tests/test_task{1,2,3}_*.py`, `test_shared.py`, `test_api.py` (~large; no keys) |
| Opt-in live gates | `RUN_LLM_INTEGRATION=1`, `RUN_LIVE_EVALS=1` |
| Historical artifacts | `evals/*/results/*`, `evals/MULTI_MODEL_MATRIX.md`, vision benchmarks |
| LangSmith datasets | `evals/upload_to_langsmith.py` |

### 3.2 Cost discipline & selective LLM

- Every major LLM path records via `CostTracker.record_call(task, operation, trace_id)`.
- Task 3 rule-first: modern HTML often **$0**; LLM only on low confidence / sparse items / missing required set.
- Task 1 LLM limited to match-fallback + summary (plus auto-router stages).
- Task 2 `$0` fast-path for static-compatible sites.
- Per-task default caps: T1 $0.30, T2/T3 $0.50 (`DEFAULT_BUDGET_CAP_USD`).
- Auto-router + T3 pipeline can **stop** when budget exceeded.

### 3.3 Silent-failure resistance

- **Task 2:** `_guard_against_silent_success` — hedge phrases → `not_found`; ungrounded numbers → `unverified`; blocked URL markers; stuck-loop detection.
- **Task 3:** NOT_FOUND honesty; single strict status heuristic; soft-fail LLM stages with `stages_used` audit trail.
- **Task 1:** dry-run defaults; write skill gated by explicit release intent in auto-router; secret redaction in logs/sandbox.

### 3.4 Observability primitives

- `X-Trace-ID` + structlog context.
- Optional LangSmith `@traced` roots on `run_skill`, auto-router, `BrowserAgent.run`, `extract_10k`.
- SSE progress events for long runs.
- Failure taxonomies (`FailureType`, healer root causes, `failure_modes` lists).

### 3.5 Safety defaults

- `build-and-release` dry-run first.
- Sandbox env scrub of API tokens.
- SEC User-Agent + rate limit + download size ceiling.
- Headless browser, no local FS mounts by design.

---

## 4. Component-level gap analysis

### 4.1 Event-driven backbone — **MISSING**

| Need | Today | Gap |
|------|-------|-----|
| Durable event bus | None (no Redis Streams, no Postgres LISTEN/NOTIFY) | Entire backbone |
| Canonical event schema | Ad-hoc SSE dicts per router | Unified envelope: `event_id`, `event_type`, `source`, `payload_hash`, `trace_id`, `occurred_at`, `idempotency_key` |
| Producers | HTTP clients only | Webhooks (GitHub, SEC RSS/EDGAR), log tailers, alert sources, social/pollers, agent self-emits |
| Consumers / workers | In-request asyncio | Separate worker processes with consumer groups |
| Replay / DLQ | None | Failed event quarantine + replay API |
| Swappable transport | N/A | Abstraction: `EventBus` protocol → Redis or PG NOTIFY |

**SSE is not a backbone.** It is a progress channel tied to the HTTP connection; drop-on-full (`maxsize=200`) and no persistence.

**Highest-risk if deferred:** unattended intake, multi-replica work, and publish/outbox patterns cannot land cleanly without events or a job table that *acts* as an event log.

---

### 4.2 State & persistence — **CRITICAL GAP**

| Data domain | Today | Production need |
|-------------|-------|-----------------|
| Job / run records | Ephemeral | `runs` table: status, task, input hash, result ref, cost, failure_type, timestamps |
| Evidence packs | In response JSON | Versioned packs: inputs, intermediate artifacts, outputs, hashes, model/prompt versions |
| Cost ledger | In-process list | Append-only store; multi-replica safe; exportable |
| Idempotency | T1 in-process dict; T3 content disk cache | Shared Redis/Postgres keyed by content hash |
| SEC filings | `/tmp` disk | Object store or durable volume shared across workers |
| Browser artifacts | `/tmp` screenshots | Object store + retention policy |
| Reconciliation state | None | Expected vs actual artifact versions; gate decisions |

**SQLite is acceptable for single-node Phase 1** if schema is Postgres-compatible enough to migrate. Multi-worker requires Postgres (or Redis for cache + Postgres for truth).

**Missing dependency reality:** `requirements.txt` has **no** `sqlalchemy`/`asyncpg`/`redis`/`aiosqlite`. Adding persistence is greenfield.

---

### 4.3 Progressive Improvement Controller — **CRITICAL GAP**

| Capability | Status | Evidence |
|------------|--------|----------|
| Nightly / scheduled evals | **Absent** | No `.github/workflows`; no cron worker |
| Prompt version registry | **Partial** | Files under `prompts/`; human READMEs |
| Prompt promotion automation | **Absent** | No score gate, no canary, no active pointer store |
| Prompt loader correctness | **Bug/debt** | T3 loader only tries `v3→v2→v1` while `v4_boundary_refine.txt` exists on disk — docs claim v4 active |
| Failure collector → eval set | **Manual only** | Failures logged; humans edit `eval_set.json` |
| Confidence calibration | **Static thresholds** | T3 `0.55`, T2 verify `0.4`, skill match `0.5` — no empirical ECE loop |
| Cost/quality reward | **Tracked not optimized** | Cost in ledger + eval reports; no multi-objective selection |
| Threshold tuning | **Hardcoded** | Env only for some T3 vision caps |
| LLM-as-judge in shared evaluator | **Documented, not implemented** | `evaluator.py` has deterministic checkers only |

**What exists that the controller can build on:**
1. Versioned prompt files + changelogs  
2. Deterministic scorers with cost/latency/failure_type  
3. Committed result history under `evals/*/results/`  
4. Multi-model + vision differential runners  
5. LangSmith dataset upload  

**Recommended control loop (not present):**

```
production failure / low confidence
  → FailureCollector (hash, inputs, taxonomy, evidence pointers)
  → proposed eval case (human or auto PR)
  → scheduled eval suite
  → compare prompt_version A vs B
  → promote if quality ≥ floor AND cost ≤ budget AND no regression
  → active pointer update + audit log
```

---

### 4.4 Orchestration — **HIGH GAP**

| Need | Today | Gap |
|------|-------|-----|
| Cross-task DAG | None | Foundry workflows: e.g. SEC extract → browser verify → skill security-scan |
| Durable step state | None | Resume after worker crash |
| Parallelism | Limited (auto-router sequential skills; agent serial steps) | Safe fan-out with caps |
| Cancellation | Client disconnect only | Cooperative cancel token + job status `cancelled` |
| LangGraph | In `requirements.txt` | **No `StateGraph` usage in `src/`** — orchestration is hand-rolled |
| Shared harness | Implemented | **`execute_with_harness` only used in `tests/test_shared.py`** |

Task-local loops (PEOH, skill engine, 4-stage SEC) are good **leaf workflows**. Production needs a **meta-orchestrator** that schedules leaves as jobs with budgets and gates.

---

### 4.5 Production hardening — **HIGH GAP**

| Area | Present | Missing / weak |
|------|---------|----------------|
| Container deploy | Dockerfile + zbpack | Multi-stage, non-root, resource limits, multi-service split |
| Health | `GET /health` always ok | Liveness vs readiness; probe LLM key, Chromium, DB, disk, queue depth |
| Metrics | Session cost JSON | Prometheus counters/histograms; SLOs |
| Circuit breakers | Class in `harness.py` | Not wired to OpenRouter/NIM/GitHub/SEC |
| Budgets | T3 + auto-router | Task2 mid-loop; global `Settings.max_cost_per_request_usd` **never read**; pre-call token caps |
| Token accounting | char/4 estimates | Provider usage metadata when available (billable-grade) |
| AuthN/Z | None | API keys / mTLS / signed webhooks for unattended paths |
| Rate limit inbound | None | Abuse protection on open CORS demo API |
| Concurrency caps | SEC semaphore; Playwright implicit | Global browser pool; clone concurrency; queue backpressure |
| Isolation | subprocess sandbox; headless browser | Stronger sandbox for untrusted repo code; browser-as-a-service optional |
| Multi-replica safety | Weak | In-memory caches/metrics break HA |
| Secrets | `.env` | Vault/KMS; never long-lived GH token in request body for unattended |

**Task2 status stub** (`GET /status/{trace_id}` returns always `"completed"`) is an explicit admission that async jobs were planned but not built.

---

### 4.6 Control surface — **MEDIUM GAP**

| Need | Today |
|------|-------|
| Ops CLI | None (`python -m evals...` only) |
| Admin API | None |
| Dashboard | Demo Jinja task runners + system HTML for health/metrics/models |
| Kill switches | None |
| Cache flush / budget admin | Code-level only (`fetcher.clear_cache`) |
| Job inspect / replay | None |

---

## 5. Target core loop — stage-by-stage gaps

### 5.1 Noise Intake

| Noise type | Today | Gap |
|------------|-------|-----|
| GitHub alerts / PR events | Manual skill run | Webhook → event → skill plan |
| SEC filings | Manual extract by CIK/accession/URL | Watchlist + EDGAR index/RSS consumer |
| Web pages | Manual browser task | Scheduled monitors / alert-driven tasks |
| Logs / agent outputs | Not ingested | Structured intake schema + normalizer |
| Social signals | None | Optional Phase 4+ adapter (rate/cost gated) |

### 5.2 Triage & Filter

- **Present (domain-local):** T2 fast-path intent; T3 rule confidence; T1 exact/fuzzy skill match.
- **Missing (foundry-level):** unified triage stage that classifies noise → `{drop, rule_only, llm_light, llm_heavy, human_gate}` with cost estimate **before** enqueue.

### 5.3 Validate & Pack

- **Present:** Pydantic result models; T3 validator; T2 grounding guards.
- **Missing:** durable **Evidence Pack** (`pack_id`, content hashes, prompt/model versions, stage traces, source URLs, screenshots refs) suitable for audit and reconciliation.

### 5.4 Reconcile & Gate

- **Present:** Inline validation; dry-run gates; budget exceptions mid-pipeline (partial).
- **Missing:** publish gate policy engine:
  - quality floors (eval-derived or static)
  - cost ceilings
  - idempotency (same content hash → no re-publish)
  - confidence calibration thresholds
  - human approval for write-side effects (T1 release)

### 5.5 Publish

- **Present:** JSON HTTP response; optional SSE completion event.
- **Missing:** outbox pattern, webhooks, topic publish, artifact store, signed result manifests.

### 5.6 Feedback Flywheel

- **Present:** human process (bug → new eval case → prompt vN).
- **Missing:** automated collector, scheduled eval gate, promotion records, calibration updates.

---

## 6. Per-task production readiness

### Task 1 — CI/CD Skills

| Dimension | Score | Notes |
|-----------|-------|-------|
| Determinism / idempotency | Strong (single process) | SHA cache; needs Redis/DB for multi-replica |
| Write safety | Strong | dry-run default; release intent gate |
| Silent failure | Medium | Engine SUCCESS wraps skill findings; LLM summary not grounded to findings |
| Unattended ops | Weak | No GH webhooks; shared `GITHUB_TOKEN`; subprocess sandbox only |
| Cost control | Medium | Auto-router yes; single skill always summarizes with LLM |

### Task 2 — Browser Agent

| Dimension | Score | Notes |
|-----------|-------|-------|
| Grounding / honesty | **Strong** | Silent-failure guard is highest-value behavior |
| Cost control | Weak–medium | Multi-LLM loop; budget table unused mid-run |
| Idempotency | Weak | Non-deterministic web; no client idempotency key |
| Unattended ops | Weak | Sync HTTP; stub status; browser on app process |
| Scale | Weak | Chromium concurrency unbounded by platform |

### Task 3 — SEC 10-K

| Dimension | Score | Notes |
|-----------|-------|-------|
| Cost discipline | **Strong** | Rule-first; stages_used; budget check after Stage 2 |
| Correctness tooling | Strong | Validator + optional XBRL; honest NOT_FOUND |
| Idempotency | Medium | Content cache; no result version key `(cik, accession, pipeline_version)` |
| Unattended ops | Weak | No watchlist scheduler; process-local rate limit |
| Prompt loader | Debt | v4 on disk not auto-selected |

---

## 7. Shared harness honesty check

Important for plan accuracy (easy to overstate from docs):

1. **`execute_with_harness` is unused by tasks** — resilience is reimplemented per domain (healer, SEC retries, GitHub FastFail).
2. **“LLM-as-judge” in architecture docs is aspirational** for the shared evaluator; offline evals are deterministic.
3. **`langgraph` is a dependency without StateGraph usage** — orchestration is imperative.
4. **Global cost settings** (`max_cost_per_request_usd`, `max_tokens_per_request`) are config dead code relative to task-level caps.
5. **`HealthResponse.tasks` is static** — not a readiness probe.
6. **Prompt README at `prompts/README.md`** still describes old `v1_initial/` layout; real structure is per-task folders.

---

## 8. Dependency & packaging gaps

| Item | Note |
|------|------|
| No DB/queue libs | Need explicit, justified adds: e.g. `sqlalchemy`+`aiosqlite`/`asyncpg`, optional `redis` |
| `tenacity` / `asyncio-throttle` | Present but underused relative to custom retries |
| Single process Dockerfile | API + browser + clone work compete for CPU/RAM |
| No service split | Production likely needs `api` + `worker` (+ optional `scheduler`) |
| No CLI entry point | `pyproject.toml` lacks console scripts |

---

## 9. Risk register (residual)

| Risk | Impact | Likelihood | Mitigation direction |
|------|--------|------------|----------------------|
| Rewrite thrash of working task engines | High | Medium | Adapter pattern; preserve public APIs |
| Eval regression while building platform | High | Medium | Gate every phase on `pytest` + smoke evals |
| Cost blow-up with unattended T2 | High | High | Hard budget + concurrency + triage drop rates |
| Multi-replica split-brain caches | High | High if scale early | Shared Redis/Postgres before HA |
| SEC ban / rate limit with many workers | High | Medium | Distributed rate limiter + shared cache |
| Unattended T1 write skills | Critical | Low if dry-run kept | Policy engine; human gate; least-privilege GH App |
| Prompt auto-promotion without human | High | Medium if rushed | HITL promotion for Phase 1–2; auto only after floors stable |
| Scope creep into social/noise everything | Medium | High | Phase intake adapters one source at a time |
| Char/4 cost under/over-estimate | Medium | High | Prefer provider usage when available |
| Auth bolted on late | High | Medium | Introduce service auth with first public webhook |

---

## 10. Highest-leverage improvements (ordered)

1. **Durable run ledger + job API** (even SQLite) — unblocks status, replay, metrics history, evidence packs  
2. **Event/job worker split** — unblocks unattended intake without holding HTTP connections  
3. **Unified Evidence Pack + content-hash idempotency** — auditability + reconcile/gate foundation  
4. **Budget enforcement everywhere** (esp. Task 2) + wire global settings  
5. **Failure collector → proposed eval cases** — accelerates flywheel without full auto-promotion  
6. **Nightly/CI eval gate** — protects quality during platform build  
7. **Prompt registry with active pointer + fix T3 v4 load** — makes promotion real  
8. **Deep readiness + Prometheus metrics** — ops surface  
9. **Wire `CircuitBreaker` + shared harness** at provider/GitHub/SEC boundaries  
10. **Triage classifier** for noise types before expensive LLM paths  

---

## 11. Explicit non-goals for early phases

- Full multi-tenant SaaS billing  
- Replacing Playwright with a commercial browser API (optional later)  
- RL / automatic prompt rewriting without human review  
- Full social-firehose ingestion at day one  
- Replacing Pydantic task schemas with a generic “any noise” free-form store without contracts  

---

## 12. Conclusion

Signal Foundry has already solved the hard **domain** problems for three distinct failure patterns (deterministic CI, interactive browser uncertainty, messy SEC text). The gap to Production Foundry is almost entirely **platform + closed-loop operations**:

| Layer | Readiness |
|-------|-----------|
| Domain engines (T1–T3) | Prototype → near production **as libraries** |
| Eval culture | Strong foundation |
| Shared cost/trace/error hygiene | Strong single-process |
| Event backbone / persistence / workers | **Not started** |
| Progressive improvement controller | **Not started** (manual process only) |
| Publish / outbox / gates | **Not started** |
| Hardened multi-worker ops | **Not started** |

**Phase 0 recommendation:** Proceed to implement Phases 1–4 per `PHASE0_IMPLEMENTATION_PLAN.md`, prioritizing a thin durable spine and eval flywheel **before** expanding noise sources or auto-promotion magic.

---

*End of Phase 0 gap analysis. No implementation code in this deliverable.*
