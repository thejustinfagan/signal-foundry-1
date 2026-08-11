# Phase 3 Status — Progressive Improvement Controller

**Branch:** `production-foundry`  
**Status:** Shipped  
**Date:** 2026-08-11  
**Baseline:** Phase 2 (workers, bus, gates, outbox, CLI, GH webhook)

---

## What shipped

### New modules (`src/foundry/improve/`)

| Module | Role |
|--------|------|
| `scheduler.py` | `foundry improve run-nightly` + status snapshot |
| `eval_runner.py` | Unified `EvalReport` v1; smoke + normalize_latest |
| `failure_collector.py` | Signature hash dedupe → `evals/_inbox/` only |
| `prompt_registry.py` | DB active pointer + filesystem fallback |
| `promotion.py` | Floors + HITL confirm + audit + rollback |
| `calibration.py` | (confidence, outcome) store; ECE bins; **no auto-apply** |
| `reward.py` | `score = success - λ·cost - μ·latency_norm` |
| `cost_sink.py` | Best-effort dual-write CostTracker → `cost_records` |

### Persistence

| Table | Purpose |
|-------|---------|
| `failure_signatures` | Dedupe key + inbox path + hit count |
| `calibration_samples` | Offline reliability samples |
| `promotion_events` | HITL promote/reject/rollback audit |
| `prompt_versions` | Active pointer per (task, stem) |

### CLI

```bash
python -m src.foundry.cli improve run-nightly [--mode smoke|normalize_latest]
python -m src.foundry.cli improve status
python -m src.foundry.cli improve list-inbox
python -m src.foundry.cli improve calibrate [--task task3_sec]
python -m src.foundry.cli improve promote --task … --stem … \
  --from-version … --to-version … \
  --active-report … --candidate-report … \
  --confirmed-by … --confirm
```

### HTTP (admin)

| Endpoint | Behavior |
|----------|----------|
| `GET /api/v1/foundry/improve/status` | Inbox + registry + guards |
| `GET /api/v1/foundry/improve/promotions` | Audit list |
| `POST /api/v1/foundry/improve/promotions/propose` | Floors only |
| `POST /api/v1/foundry/improve/promotions/confirm` | Requires `confirm` + `confirmed_by` |
| `GET /api/v1/foundry/improve/inbox` | Proposed cases |

### Docs / ops

- `evals/_inbox/README.md` — human review process  
- `prompts/REGISTRY.md` — active pointers + promotion policy  
- `.github/workflows/nightly-evals.yml` — scheduled offline smoke  

### Prompt loader wiring

Task loaders prefer `resolve_prompt_text_sync` (shared discovery) with existing
fallback chains. Active DB pointers apply via async `resolve_prompt_text` when
callers opt in; import-time constants stay disk-only (safe).

### Promotion policy (HITL-first)

1. success_rate floor (ε=0.02)  
2. no critical tag regression (`edge_case`, `grounding`)  
3. cost slack (15%)  
4. human `--confirm` + `confirmed_by`  
5. audit row  
6. reversible rollback  

**Auto-promotion without human is OFF.**

---

## Success metrics checklist

| Metric | Status |
|--------|--------|
| Nightly/on-demand unified report | Yes (`foundry.eval_report.v1` + bundle) |
| Failure → `_inbox` with hash dedupe | Yes |
| Promotion blocked on regression fixture | Yes (tests) |
| Calibration report (bins / ECE) | Yes |
| Eval counts not reduced (T1≥8, T2≥46, T3≥37) | Guarded in runner + GHA |
| pytest green | Required before merge |
| PHASE3_STATUS.md | This file |
| Committed | Yes |

---

## Residual / next (Phase 4)

- Auth on foundry admin routes  
- Prometheus text metrics  
- Redis cache / streams production harden  
- SEC watchlist + alert intake  
- SLO doc + ops dashboard  
