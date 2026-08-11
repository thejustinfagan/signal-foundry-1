# Production Foundry — Executive Summary

**Status:** MVP shipped (Phases 1–4)  
**Branch:** `production-foundry`  
**Principle:** Wrap T1/T2/T3 engines; never rewrite them. Eval-first. Safety defaults.

---

## Architecture

```mermaid
flowchart TB
  subgraph Intake
    GH[GitHub Webhook HMAC]
    AL[Alert Webhook HMAC]
    SEC[SEC Watchlist Poller]
    HTTP[Manual Job API]
  end

  subgraph Control
    API[FastAPI API]
    CLI[foundry CLI]
    DASH[/foundry dashboard]
    AUTH[API Key Auth]
  end

  subgraph Spine
    BUS[Event Bus memory/Redis]
    JOBS[(Jobs SQLite/Postgres)]
    TRI[Triage]
    ORCH[Orchestrator]
    GATE[Publish Gates]
    OUT[Outbox]
    PACK[Evidence Packs]
  end

  subgraph Engines
    T1[Task1 Skills]
    T2[Task2 Browser]
    T3[Task3 SEC]
  end

  subgraph Improve
    NIGHT[Nightly Eval Smoke]
    INBOX[evals/_inbox]
    REG[Prompt Registry HITL]
    CAL[Calibration ECE]
  end

  GH --> API
  AL --> API
  SEC --> CLI
  HTTP --> API
  API --> AUTH
  AUTH --> JOBS
  API --> BUS
  BUS --> ORCH
  CLI --> JOBS
  JOBS --> TRI --> ORCH
  ORCH --> T1 & T2 & T3
  ORCH --> PACK --> GATE --> OUT
  ORCH --> JOBS
  NIGHT --> INBOX
  ORCH -.->|failures| INBOX
  REG --> T1 & T2 & T3
  CAL --> REG
  DASH --> JOBS
```

### Core loop

**Noise → Intake → Triage → Job → Orchestrator (thin wrap) → Evidence Pack → Gate → Outbox → Feedback (inbox / nightly / HITL promote)**

---

## What you can run unattended

```bash
# 1) API (sync demos + job create + webhooks + dashboard)
export FOUNDRY_JOBS=1
export FOUNDRY_API_KEYS=change-me          # recommended in prod
export FOUNDRY_GITHUB_WEBHOOK_SECRET=...
export DATABASE_URL=sqlite+aiosqlite:///./data/foundry.db
uvicorn src.main:app --host 0.0.0.0 --port 8080

# 2) Worker (separate process)
python -m src.worker
# or: python -m src.foundry.cli worker once   # cron-friendly

# 3) Improve (cron / GHA — offline smoke by default)
python -m src.foundry.cli improve run-nightly --mode smoke

# 4) Optional SEC watchlist
python -m src.foundry.cli intake sec-watchlist
```

Docker:

```bash
docker compose up --build
# with Redis:
# FOUNDRY_BUS=redis FOUNDRY_REDIS_URL=redis://redis:6379/0 docker compose --profile redis up --build
```

---

## Phase map

| Phase | Theme | Docs |
|-------|-------|------|
| 0 | Plan + gap analysis | `PHASE0_*` |
| 1 | Durable spine (jobs, packs, budgets, /ready) | `PHASE1_STATUS.md` |
| 2 | Workers, bus, triage, gates, outbox, GH webhook | `PHASE2_STATUS.md` |
| 3 | Improve: nightly, inbox, registry, HITL promote, calibration | `PHASE3_STATUS.md` |
| 4 | Auth, Prometheus, Redis harden, SEC/alert intake, SLO | `PHASE4_STATUS.md`, `SLO.md` |

---

## Non-negotiables (still true)

1. Do **not** rewrite T1/T2/T3 engines — wrap only.  
2. Offline `pytest tests/ -v` stays green.  
3. Dry-run / write safety remains default.  
4. **Prompt auto-promotion WITHOUT human is OFF.**  
5. Failure collector writes to `evals/_inbox/` only — never auto-mutate goldens.  
6. Secrets never committed; packs redact tokens.

---

## Residual risks

| Risk | Mitigation |
|------|------------|
| SQLite multi-writer | Single worker or move to Postgres |
| Live site ToS / bot blocks (T2) | Silent-failure guard + blocked URL markers |
| SEC rate limits | Token bucket + User-Agent + rps cap |
| Auto-eval corruption | Inbox-only proposals |
| Cost blow-up | Per-request + optional daily budget |
| Redis optional path untested in CI without Redis | Memory fallback always |

---

## Key URLs

| Path | Role |
|------|------|
| `/health` | Liveness |
| `/ready` | Deep readiness |
| `/metrics` | Cost JSON (stable) |
| `/metrics/prometheus` | Prometheus scrape |
| `/foundry` | Ops dashboard |
| `/api/v1/foundry/jobs` | Job API |
| `/api/v1/foundry/webhooks/github` | GH intake |
| `/api/v1/foundry/webhooks/alert` | Alert intake |

---

## Confirm: Production Foundry MVP

When API + worker + improve run with green offline tests, gated publish, HITL prompt promotion, and ≥2 automated intakes (GitHub webhook + SEC watchlist / alert), the **Production Foundry MVP is shipped**.
