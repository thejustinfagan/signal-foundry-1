# Production Foundry — Service Level Objectives

**Scope:** Foundry platform spine (jobs, workers, intake, improve).  
**Task engines (T1/T2/T3)** retain their own eval quality bars; this doc covers platform SLOs.

---

## 1. Availability

| SLO | Target | Measurement |
|-----|--------|-------------|
| API liveness (`/health`) | 99.5% monthly | Probe success |
| API readiness (`/ready`) | 99% monthly (excl. planned maint.) | DB + pack dir probes |
| Worker job progress | At least one claim/complete cycle per 5m when queue non-empty | Worker logs / job `updated_at` |

---

## 2. Latency

| Metric | Target | Notes |
|--------|--------|-------|
| Job create API p95 | < 200 ms | SQLite local; higher on remote Postgres |
| Job pickup latency p95 (worker poll) | < 5 s | `FOUNDRY_WORKER_POLL_INTERVAL` default 1s |
| Sync T1/T2/T3 APIs | Unchanged from demo UX | Not gated on worker |
| SEC fetch spacing | ≥ 100 ms between requests / ≤ 8–10 rps aggregate | `FOUNDRY_SEC_RPS` + distributed limiter when Redis set |

---

## 3. Cost / budget

| Control | Default | Behavior |
|---------|---------|----------|
| Per-request ceiling | `MAX_COST_PER_REQUEST_USD=2.00` | Clamps task defaults downward |
| Task defaults | T1 $0.30 / T2 $0.50 / T3 $0.50 | Via CostTracker |
| Daily org kill-switch | `FOUNDRY_DAILY_BUDGET_USD=0` (off) | When >0, reject new spend at cap |
| Nightly improve | Offline smoke | $0 without keys |

---

## 4. Quality

| Signal | Target |
|--------|--------|
| Offline unit tests | 100% pass on PR |
| Golden eval counts | T1 ≥ 8, T2 ≥ 46, T3 ≥ 37 (never reduced by platform work) |
| Prompt promotion | HITL only; floors on success_rate / critical tags / cost |
| Failure → eval | Proposed under `evals/_inbox/` only; no auto-merge |
| Publish gate | Dry-run default; block unverified T2; block unapproved T1 writes |

---

## 5. Observability

| Endpoint | Format |
|----------|--------|
| `GET /metrics` | JSON cost session (stable for demos) |
| `GET /metrics/prometheus` | Prometheus text |
| `GET /foundry` | Minimal ops HTML dashboard |
| `GET /api/v1/foundry/dashboard` | JSON dashboard |
| structlog + optional LangSmith | Trace IDs on every request |

---

## 6. Security

| Control | Target |
|---------|--------|
| Foundry admin auth | When `FOUNDRY_API_KEYS` set, unauthenticated write/admin → 401 |
| GitHub webhook | HMAC SHA-256 when secret set |
| Alert webhook | HMAC when `FOUNDRY_ALERT_WEBHOOK_SECRET` set |
| Secrets | Never in packs / logs (redaction) |

---

## 7. Error budget (practical)

- Prefer **degraded sync mode** (API without worker) over hard downtime.  
- Prefer **drop-on-budget** and **gate block publish** over silent bad publishes.  
- Prefer **inbox proposal** over auto-mutating eval goldens.
