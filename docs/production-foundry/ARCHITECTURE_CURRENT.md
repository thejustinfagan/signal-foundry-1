# Architecture Current — Signal Foundry (as of Phase 0)

> Snapshot of what exists **today** on branch `production-foundry`.
> This is a prototype-grade evaluation-first monorepo, not yet an unattended production foundry.

## System shape

```
                    ┌──────────────────────────┐
                    │   FastAPI (src/main.py)  │
                    │  /health /metrics /docs  │
                    │  Jinja UIs /task1|2|3    │
                    └────────────┬─────────────┘
                                 │
           ┌─────────────────────┼─────────────────────┐
           │                     │                     │
  ┌────────▼────────┐  ┌─────────▼────────┐  ┌────────▼────────┐
  │ Task 1 CI/CD    │  │ Task 2 Browser   │  │ Task 3 SEC 10-K │
  │ /api/v1/skills  │  │ /api/v1/browser  │  │ /api/v1/sec     │
  └────────┬────────┘  └─────────┬────────┘  └────────┬────────┘
           │                     │                     │
           └─────────────────────┼─────────────────────┘
                                 │
              ┌──────────────────┼──────────────────┐
              │                  │                  │
     ┌────────▼──────┐  ┌────────▼──────┐  ┌───────▼────────┐
     │ CostTracker   │  │ structlog +   │  │ LLM provider   │
     │ (in-process)  │  │ LangSmith opt │  │ OR + NVIDIA    │
     └───────────────┘  └───────────────┘  └────────────────┘
```

**Execution model:** single-process uvicorn. All work is request-synchronous
(or request-scoped SSE). No workers, no durable queue, no DB of record.

## Repository layout (production-relevant)

| Path | Role |
|------|------|
| `src/main.py` | Unified FastAPI entry; mounts task routers; `/health`, `/metrics` |
| `src/config.py` | Env settings + `MODEL_REGISTRY` |
| `src/llm_provider.py` | ChatOpenAI → OpenRouter / NVIDIA NIM factory |
| `src/shared/` | Harness, cost tracker, evaluator, schemas, tracing, LLM utils/errors |
| `src/task1_cicd/` | Skill engine, registry, sandbox, GitHub client, auto-router, skills |
| `src/task2_browser/` | PEOH agent, planner/executor/observer/healer, vision, fast-path |
| `src/task3_sec/` | 4-stage hybrid pipeline, rule parser, LLM refiner, validator, XBRL |
| `evals/` | Per-task CLI runners + JSON sets (T1:8, T2:46, T3:37) + results |
| `prompts/` | Versioned prompt files per task (manual promotion) |
| `tests/` | Large offline unit suite + opt-in live LLM/eval tests |
| `Dockerfile` / `zbpack.json` | Single-container deploy (Zeabur-oriented) |
| `templates/` + `static/` | Demo task UIs + system HTML pages |

## Shared infrastructure (what it actually does)

| Module | Status | Notes |
|--------|--------|-------|
| `cost_tracker.py` | **Live** | Singleton in-memory ledger; `/metrics`; `BudgetExceededError` |
| `logger.py` | **Live** | structlog JSON + `X-Trace-ID` middleware |
| `llm_provider.py` | **Live** | Dual provider; free-text model IDs; per-request user keys |
| `llm_utils.py` | **Live** | `coerce_message_text`, JSON extractors (thinking-mode safe) |
| `llm_errors.py` | **Live** | Provider error → actionable categories |
| `llm_validation.py` | **Live** | Model/key preflight on routers |
| `tracing.py` | **Opt-in** | `@traced` + LangSmith; no-op without env |
| `schemas.py` | **Live** | `ExecutionResult`, `FailureType`, `HealthResponse` |
| `harness.py` | **Code-only** | Circuit breaker + `execute_with_harness` — **used only in tests** |
| `evaluator.py` | **Library** | Deterministic helpers; task runners use custom scorers |

## Task pipelines (condensed)

### Task 1 — CI/CD Skills (`src/task1_cicd/`)

- **Paths:** `POST /run`, `/stream`, `/auto/run`, `/auto/stream`; `GET /list`
- **Core:** `skill_engine.run_skill` (13-step); `auto_router` PEPS loop
- **LLM:** skill match (fallback tier only) + result summary; auto plan/decide/synthesize
- **Safety:** `dry_run=True` default; secrets stripped from sandbox env; tag create gated
- **Idempotency:** in-process cache `cicd:v1:{owner}/{repo}:{branch}:{skill}:{sha[:12]}:{dry_run}`, TTL 1h
- **Budget:** auto-router honors `budget_cap_usd`; single-skill path soft

### Task 2 — Browser Agent (`src/task2_browser/`)

- **Paths:** `POST /execute`, `/stream`; `GET /status/{trace_id}` (**stub**)
- **Core:** optional `$0` fast-path → plan → execute/heal → reactive decide/verify → silent-failure guard
- **Strengths:** AOM-first locators; healer taxonomy; `_guard_against_silent_success` (hedges, ungrounded numbers, blocked URLs)
- **Gaps:** no result cache; no mid-run budget hard-stop; long-lived Chromium on app process

### Task 3 — SEC 10-K (`src/task3_sec/`)

- **Paths:** `POST /extract`, `/stream`; `GET /filings/{cik}`, `/company/{cik}`
- **Core:** fetch → normalize → rule parse → selective LLM refine → validate → optional XBRL
- **LLM gate:** confidence `< 0.55` OR items `< 10` OR incomplete required set; modern HTML often **$0**
- **Caching:** memory + disk (`SEC_CACHE_DIR`, SHA256 URL keys); SEC rate limit (~8 rps)
- **Audit:** `processing_metadata.stages_used`; NOT_FOUND uses `char_range=[0,0]`

## Observability & ops today

| Surface | Behavior |
|---------|----------|
| `/health` | Always `ok`; static task map `"ready"` — no dependency probes |
| `/metrics` | Session cost aggregate from in-process `CostTracker` |
| SSE streams | Request-scoped progress for all three tasks |
| LangSmith | Optional env-gated auto-trace of LLM + `@traced` task roots |
| Auth | None on the service API (open CORS `*`) |
| CI / cron | **No** `.github/workflows`; evals are manual CLI |

## Data stores today

| Data | Store | Durability |
|------|-------|------------|
| LLM cost records | Process list | Lost on restart / not multi-replica |
| Task1 skill results | Process dict | 1h TTL |
| SEC filings | Process + local disk `/tmp/...` | Local only |
| Browser steps/screenshots | Memory + `/tmp` | Ephemeral |
| Run history / evidence packs | **None** | HTTP response + logs only |
| Prompt versions | Git files under `prompts/` | Manual |
| Eval results | Files under `evals/*/results/` | Operator-committed |

## Evaluation posture (strength)

- Offline pytest: large unit coverage, no API keys required
- Live CLI: `python -m evals.task{1,2,3}.run_eval` + vision benchmark
- Deterministic scorers (status, grounding, char_range/coverage, dry-run safety)
- Versioned prompts with human changelogs (T2 README especially strong)
- Multi-model matrix notes; LangSmith dataset upload script

**Not present:** nightly evals, prompt auto-promotion, production failure → eval absorption, empirical confidence calibration, reward-driven selection.

## Design philosophy already encoded (preserve)

1. **Harness > model** — rules first, LLM when necessary  
2. **Evaluation-first** — know correct before shipping  
3. **Cost discipline** — track every LLM call; selective refinement  
4. **Honest failure** — silent-success guards, explicit NOT_FOUND / unverified  
5. **Safety defaults** — dry-run, sandbox env scrubbing, write gates  

These are the cultural assets Production Foundry must **strengthen**, not replace.
