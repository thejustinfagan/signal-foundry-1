# Eval Inbox — Proposed Cases from Production Failures

This directory holds **proposed** evaluation cases written by the Foundry
failure collector (`src/foundry/improve/failure_collector.py`).

## Rules (non-negotiable)

1. **Never auto-merge** these files into golden `eval_set.json` / `scenarios.json`.
2. Human review is required before any case is promoted into a golden set.
3. Redact secrets (tokens, API keys, PII) before merging.
4. Prefer stable, reproducible inputs (public URLs, cached SEC filings, fixtures).

## Review process

```bash
# List proposals
python -m src.foundry.cli improve list-inbox

# Or inspect files
ls evals/_inbox/*.json
```

For each proposal:

1. Confirm the failure is real and actionable (not a transient outage).
2. Redact secrets; trim oversized payloads.
3. Add expected assertions / scoring fields matching the task eval schema.
4. Copy into the correct golden set:
   - Task 1: `evals/task1/scenarios.json`
   - Task 2: `evals/task2/eval_set.json`
   - Task 3: `evals/task3/eval_set.json`
5. Delete or archive the inbox file after merge (optional).
6. Run offline tests + task eval smoke.

## Schema

Proposals use `schema: foundry.inbox_case.v1` with:

- `signature_hash` — stable dedupe key
- `task`, `failure_type`, `failure_modes`
- `input`, `result_summary`, `trace_id`, `job_id`
- `do_not_auto_merge: true`

Duplicate production failures increment a DB counter and **do not** write a second file.

## Related

- Nightly smoke: `python -m src.foundry.cli improve run-nightly`
- Calibration reports: `evals/_inbox/calibration/`
- Promotion is separate (prompt registry) and also HITL-gated.
