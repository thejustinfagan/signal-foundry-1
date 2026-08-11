# Prompt Registry — Active Pointers

Signal-Foundry keeps **prompt files on disk** under `prompts/<area>/vN_stem.txt`.
The Foundry **prompt registry** (Phase 3) adds optional DB active pointers and
an auditable promotion log. Auto-promotion is **OFF**.

## Areas

| Task | Directory | Common stems |
|------|-----------|--------------|
| Task 1 CI/CD | `prompts/cicd/` | `skill_match`, `result_summary`, `auto_router_*` |
| Task 2 Browser | `prompts/browser_agent/` | `planner`, `actor`, `verifier`, `healer` |
| Task 3 SEC | `prompts/sec_extraction/` | `boundary_refine`, `missing_item_detect`, … |

## Resolution order

1. If a DB row has `is_active=1` for `(task, stem)` **and** the file exists → use it.
2. Else filesystem fallback chain (e.g. boundary_refine: v4 → v3 → v2 → v1).
3. Import-time constants use sync disk resolution only (safe without DB).

API: `src.foundry.improve.prompt_registry.resolve_prompt_text` (async) /
`resolve_prompt_text_sync` (disk only).

## Promotion policy (HITL)

Promote candidate `P_new` over active `P_active` only if:

1. `success_rate(P_new) >= success_rate(P_active) - ε` (default ε=0.02)
2. No critical regression on tags `edge_case`, `grounding`
3. `avg_cost(P_new) <= avg_cost(P_active) * (1 + cost_slack)` (default slack=15%)
4. **Human confirms** (`foundry improve promote --confirm --confirmed-by …`)
5. Audit row written in `promotion_events`
6. Rollback via `rollback_promotion` (previous version re-activated)

```bash
# Propose floors only (API) or evaluate via promote without --confirm (rejected)

python -m src.foundry.cli improve promote \
  --task task3_sec \
  --stem boundary_refine \
  --from-version v3 \
  --to-version v4 \
  --active-report path/to/active_report.json \
  --candidate-report path/to/candidate_report.json \
  --confirmed-by alice@example.com \
  --confirm
```

## Documenting active pointers

After a confirmed promotion, update this table (human):

| Task | Stem | Active version | Notes |
|------|------|----------------|-------|
| task3_sec | boundary_refine | v4 | Default filesystem preference |
| task2_browser | planner | v3 | Disk latest |
| task2_browser | actor | v3 | Disk latest |
| task2_browser | verifier | v3 | Disk latest |
| task1_cicd | skill_match | v1 | Disk |
| task1_cicd | result_summary | v1 | Disk |

CLI status:

```bash
python -m src.foundry.cli improve status
```
