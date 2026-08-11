"""
Minimal Foundry ops dashboard data + HTML.

Served at GET /foundry (HTML) and GET /api/v1/foundry/dashboard (JSON).
"""

from __future__ import annotations

from typing import Any

from src.foundry.improve.failure_collector import list_inbox_cases
from src.foundry.improve.promotion import list_promotions
from src.foundry.improve.scheduler import improve_status
from src.foundry.jobs import list_jobs
from src.foundry.metrics_export import get_foundry_metrics
from src.foundry.publish.outbox import list_outbox


async def build_dashboard_payload() -> dict[str, Any]:
    """Assemble a single JSON payload for the ops control surface."""
    jobs = await list_jobs(limit=20)
    outbox = await list_outbox(limit=20)
    promotions = await list_promotions(limit=10)
    inbox = await list_inbox_cases()
    inbox_cases = [
        c for c in inbox if isinstance(c, dict) and c.get("schema") == "foundry.inbox_case.v1"
    ]
    improve = await improve_status()
    return {
        "schema": "foundry.dashboard.v1",
        "metrics": get_foundry_metrics().snapshot(),
        "jobs": [
            {
                "job_id": j.job_id,
                "task": j.task,
                "status": j.status.value if hasattr(j.status, "value") else j.status,
                "cost_usd": j.cost_usd,
                "pack_id": j.pack_id,
            }
            for j in jobs
        ],
        "outbox": [
            {
                "outbox_id": r.outbox_id,
                "job_id": r.job_id,
                "status": r.status,
                "channel": r.channel,
                "attempts": r.attempts,
            }
            for r in outbox
        ],
        "promotions": promotions,
        "inbox_count": len(inbox_cases),
        "improve": improve,
        "auto_promote": False,
    }


def render_dashboard_html(payload: dict[str, Any]) -> str:
    """Minimal self-contained HTML (no external assets)."""
    import html
    import json

    metrics = payload.get("metrics") or {}
    jobs = payload.get("jobs") or []
    promotions = payload.get("promotions") or []
    rows_jobs = "".join(
        f"<tr><td>{html.escape(str(j.get('job_id',''))[:12])}</td>"
        f"<td>{html.escape(str(j.get('task','')))}</td>"
        f"<td>{html.escape(str(j.get('status','')))}</td>"
        f"<td>{j.get('cost_usd', 0)}</td></tr>"
        for j in jobs[:15]
    )
    rows_promo = "".join(
        f"<tr><td>{html.escape(str(p.get('action','')))}</td>"
        f"<td>{html.escape(str(p.get('stem','')))}</td>"
        f"<td>{html.escape(str(p.get('from_version','')))}→{html.escape(str(p.get('to_version','')))}</td>"
        f"<td>{html.escape(str(p.get('confirmed_by','')))}</td></tr>"
        for p in promotions[:10]
    )
    raw = html.escape(json.dumps(payload, indent=2, default=str))
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <title>Foundry Ops</title>
  <style>
    body {{ font-family: ui-sans-serif, system-ui, sans-serif; background:#0f172a; color:#e2e8f0;
           margin:0; padding:1.5rem; }}
    h1,h2 {{ color:#f8fafc; }}
    a {{ color:#38bdf8; }}
    .cards {{ display:flex; flex-wrap:wrap; gap:1rem; margin:1rem 0; }}
    .card {{ background:#1e293b; border-radius:8px; padding:1rem 1.25rem; min-width:140px; }}
    .card strong {{ display:block; font-size:1.4rem; color:#7dd3fc; }}
    table {{ border-collapse:collapse; width:100%; margin:0.5rem 0 1.5rem; }}
    th,td {{ border-bottom:1px solid #334155; padding:0.4rem 0.6rem; text-align:left; font-size:0.9rem; }}
    th {{ color:#94a3b8; }}
    pre {{ background:#1e293b; padding:1rem; overflow:auto; border-radius:8px; font-size:0.75rem; }}
    .note {{ color:#94a3b8; font-size:0.85rem; }}
  </style>
</head>
<body>
  <h1>Production Foundry</h1>
  <p class="note">Ops control surface — jobs, costs, promotions, failures.
  Prompt auto-promotion is <strong>OFF</strong>.</p>
  <div class="cards">
    <div class="card"><span>Jobs created</span><strong>{metrics.get('jobs_created',0)}</strong></div>
    <div class="card"><span>Completed</span><strong>{metrics.get('jobs_completed',0)}</strong></div>
    <div class="card"><span>Failed</span><strong>{metrics.get('jobs_failed',0)}</strong></div>
    <div class="card"><span>Cost USD</span><strong>{metrics.get('total_cost_usd',0)}</strong></div>
    <div class="card"><span>Inbox proposals</span><strong>{payload.get('inbox_count',0)}</strong></div>
    <div class="card"><span>Packs</span><strong>{metrics.get('packs_written',0)}</strong></div>
  </div>
  <p>
    <a href="/ready">/ready</a> ·
    <a href="/metrics">/metrics (JSON cost)</a> ·
    <a href="/metrics/prometheus">/metrics/prometheus</a> ·
    <a href="/api/v1/foundry/improve/status">improve status</a>
  </p>
  <h2>Recent jobs</h2>
  <table>
    <tr><th>Job</th><th>Task</th><th>Status</th><th>Cost</th></tr>
    {rows_jobs or '<tr><td colspan="4">No jobs yet</td></tr>'}
  </table>
  <h2>Promotions (audit)</h2>
  <table>
    <tr><th>Action</th><th>Stem</th><th>Versions</th><th>By</th></tr>
    {rows_promo or '<tr><td colspan="4">No promotions yet</td></tr>'}
  </table>
  <h2>Raw JSON</h2>
  <pre>{raw}</pre>
</body>
</html>
"""
