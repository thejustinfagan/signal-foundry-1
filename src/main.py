"""
Signal-Foundry — Unified FastAPI Application.

Single entry point serving all three tasks:
- Task 1: CI/CD Skills Engine (/api/v1/skills/...)
- Task 2: Browser Automation Agent (/api/v1/browser/...)
- Task 3: SEC 10-K Extraction (/api/v1/sec/...)

Plus: dashboard, health checks, metrics, and model selection.
"""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from src.config import get_settings
from src.llm_provider import list_available_models
from src.shared.cost_tracker import get_cost_tracker
from src.shared.logger import generate_trace_id, get_logger, setup_logging
from src.shared.schemas import HealthResponse


def _enable_langsmith_tracing(settings) -> None:
    """Wire LangSmith env vars so the langchain ecosystem auto-traces calls.

    LangSmith activates automatically when these env vars are present:
      - LANGSMITH_API_KEY (or LANGCHAIN_API_KEY)
      - LANGSMITH_TRACING=true (or LANGCHAIN_TRACING_V2=true)
      - LANGSMITH_PROJECT (project name in the LangSmith UI)
    We set BOTH naming conventions for compatibility with older + newer
    langchain versions. No-op if api_key is empty (no accidental traces
    leak to a misconfigured project).
    """
    if not settings.langsmith_api_key or not settings.langsmith_tracing:
        return
    os.environ.setdefault("LANGSMITH_API_KEY", settings.langsmith_api_key)
    os.environ.setdefault("LANGCHAIN_API_KEY", settings.langsmith_api_key)
    os.environ.setdefault("LANGSMITH_PROJECT", settings.langsmith_project)
    os.environ.setdefault("LANGCHAIN_PROJECT", settings.langsmith_project)
    os.environ.setdefault("LANGSMITH_TRACING", "true")
    os.environ.setdefault("LANGCHAIN_TRACING_V2", "true")
    os.environ.setdefault("LANGCHAIN_ENDPOINT", "https://api.smith.langchain.com")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application startup and shutdown lifecycle."""
    settings = get_settings()
    setup_logging(settings.log_level)
    logger = get_logger("main")
    _enable_langsmith_tracing(settings)
    if settings.langsmith_api_key and settings.langsmith_tracing:
        logger.info(
            "langsmith_tracing_enabled",
            project=settings.langsmith_project,
            endpoint="https://api.smith.langchain.com",
        )

    # Foundry Phase 1: ensure data dirs + SQLite tables exist
    try:
        os.makedirs(settings.evidence_pack_dir, exist_ok=True)
        db_url = settings.database_url
        if "sqlite" in db_url and "///" in db_url:
            db_path = db_url.split("///", 1)[-1].split("?", 1)[0]
            if db_path and db_path != ":memory:":
                parent = os.path.dirname(os.path.abspath(db_path))
                if parent:
                    os.makedirs(parent, exist_ok=True)
        from src.foundry.db import close_db, init_db

        await init_db(settings.database_url)
        # Ensure publish dir exists (worker/API share; API does not require worker)
        try:
            os.makedirs(getattr(settings, "foundry_publish_dir", "./data/published") or "./data/published", exist_ok=True)
        except Exception:
            pass
        logger.info(
            "foundry_spine_ready",
            database_url=settings.database_url.split("://")[0] + "://…",
            evidence_pack_dir=settings.evidence_pack_dir,
            foundry_enable_jobs=settings.foundry_enable_jobs,
            foundry_bus=getattr(settings, "foundry_bus", "memory"),
        )
    except Exception as e:
        logger.warning("foundry_spine_init_failed", error=str(e)[:200])

    logger.info("application_starting", environment=settings.environment)
    yield
    try:
        from src.foundry.db import close_db

        await close_db()
    except Exception:
        pass
    logger.info("application_shutting_down")


app = FastAPI(
    title="Signal-Foundry",
    description=(
        "Evaluation-first AI systems: Claude Skills for CI/CD, "
        "browser automation agent, and SEC 10-K extraction pipeline."
    ),
    version="0.1.0",
    lifespan=lifespan,
)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Foundry Phase 4: API key auth for /api/v1/foundry/* when FOUNDRY_API_KEYS set
try:
    from src.foundry.auth import FoundryAuthMiddleware

    app.add_middleware(FoundryAuthMiddleware)
except Exception:
    pass

_base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_static_dir = os.path.join(_base_dir, "static")
_templates_dir = os.path.join(_base_dir, "templates")

if os.path.isdir(_static_dir):
    app.mount("/static", StaticFiles(directory=_static_dir), name="static")

templates = Jinja2Templates(directory=_templates_dir) if os.path.isdir(_templates_dir) else None


def _prefers_html(request: Request) -> bool:
    """Return True when a browser navigation prefers HTML over JSON."""
    accept = request.headers.get("accept", "")
    return "text/html" in accept and "application/json" not in accept


def _system_page(
    request: Request,
    title: str,
    subtitle: str,
    payload: dict,
    page_kind: str,
) -> HTMLResponse:
    """Render a reviewer-friendly system status page."""
    if templates:
        return templates.TemplateResponse(
            request,
            "system.html",
            {
                "title": title,
                "subtitle": subtitle,
                "payload": payload,
                "page_kind": page_kind,
                "raw_json": json.dumps(payload, indent=2, default=str),
            },
        )
    return HTMLResponse(f"<pre>{json.dumps(payload, indent=2, default=str)}</pre>")


# --- Middleware: Trace ID injection ---
@app.middleware("http")
async def trace_id_middleware(request: Request, call_next):
    """Inject trace ID into every request for end-to-end tracing."""
    trace_id = generate_trace_id()
    request.state.trace_id = trace_id
    response = await call_next(request)
    response.headers["X-Trace-ID"] = trace_id
    return response


# --- Core Routes ---


@app.get("/health", response_model=HealthResponse, tags=["System"])
async def health_check(request: Request):
    """Liveness probe — always OK if the process is up."""
    settings = get_settings()
    health = HealthResponse(environment=settings.environment)
    if _prefers_html(request):
        return _system_page(
            request,
            "System Health",
            "Liveness snapshot for Zeabur and the three task harnesses.",
            health.model_dump(),
            "health",
        )
    return health


@app.get("/ready", tags=["System"])
async def readiness_check(request: Request):
    """Readiness probe — DB connect, pack dir writable, settings loaded.

    Returns 200 when ready, 503 with structured reasons when not.
    """
    from fastapi.responses import JSONResponse

    from src.foundry.health import check_readiness

    result = await check_readiness()
    status_code = 200 if result.get("ready") else 503
    if _prefers_html(request):
        return _system_page(
            request,
            "System Readiness",
            "Deep dependency probes for foundry spine + task harnesses.",
            result,
            "health",
        )
    return JSONResponse(content=result, status_code=status_code)


@app.get("/api/v1/models", tags=["System"])
async def list_models(request: Request):
    """List all available LLM models with their providers."""
    payload = {"models": list_available_models()}
    if _prefers_html(request):
        return _system_page(
            request,
            "Model Registry",
            "Provider routing, reviewer key expectations, and model choices.",
            payload,
            "models",
        )
    return payload


@app.get("/metrics", tags=["System"])
async def get_metrics(request: Request):
    """Get aggregated cost and performance metrics (JSON — stable for demos)."""
    tracker = get_cost_tracker()
    payload = tracker.get_session_summary()
    if _prefers_html(request):
        return _system_page(
            request,
            "Live Cost Metrics",
            "Session-level LLM calls, estimated spend, tokens, and latency.",
            payload,
            "metrics",
        )
    return payload


@app.get("/metrics/prometheus", tags=["System"])
async def prometheus_metrics():
    """Prometheus text exposition (does not replace JSON /metrics)."""
    from fastapi.responses import Response

    from src.foundry.prometheus_metrics import render_prometheus_text

    body, content_type = render_prometheus_text()
    return Response(content=body, media_type=content_type)


@app.get("/foundry", response_class=HTMLResponse, tags=["UI"])
async def foundry_ops_dashboard():
    """Minimal Foundry ops control surface (jobs, costs, promotions, inbox)."""
    from src.foundry.dashboard import build_dashboard_payload, render_dashboard_html

    try:
        payload = await build_dashboard_payload()
    except Exception as e:
        payload = {"error": str(e)[:200], "metrics": {}, "jobs": [], "promotions": []}
    return HTMLResponse(content=render_dashboard_html(payload))


@app.get("/", response_class=HTMLResponse, tags=["UI"])
async def dashboard(request: Request):
    """Main dashboard — links to all three task UIs."""
    models = list_available_models()
    if templates:
        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "models": models,
            },
        )
    # Fallback if templates not yet created
    return HTMLResponse(
        content="""
        <!DOCTYPE html>
        <html>
        <head>
            <title>Signal-Foundry</title>
            <style>
                body { font-family: 'Inter', system-ui, sans-serif; max-width: 800px;
                       margin: 0 auto; padding: 2rem; background: #0f172a; color: #e2e8f0; }
                h1 { background: linear-gradient(135deg, #3b82f6, #8b5cf6);
                     -webkit-background-clip: text; -webkit-text-fill-color: transparent; }
                .task-card { background: #1e293b; border: 1px solid #334155;
                             border-radius: 12px; padding: 1.5rem; margin: 1rem 0;
                             transition: transform 0.2s, box-shadow 0.2s; }
                .task-card:hover { transform: translateY(-2px);
                                   box-shadow: 0 8px 25px rgba(59,130,246,0.15); }
                a { color: #60a5fa; text-decoration: none; }
                .status { color: #22c55e; font-size: 0.875rem; }
                .badge { display: inline-block; padding: 2px 8px; border-radius: 4px;
                         font-size: 0.75rem; background: #3b82f6; color: white; }
            </style>
        </head>
        <body>
            <h1>🔧 Signal-Foundry</h1>
            <p>Evaluation-first AI systems for CI/CD, browser automation, and SEC extraction.</p>

            <div class="task-card">
                <h3>📋 Task 1: CI/CD Skills Engine</h3>
                <p>GitHub CI/CD workflows as reusable Claude Skills</p>
                <span class="badge">Skills</span>
                <a href="/api/v1/skills/docs">API Docs →</a>
                <span class="status">● Ready</span>
            </div>

            <div class="task-card">
                <h3>🌐 Task 2: Browser Automation Agent</h3>
                <p>Self-healing browser automation with natural language</p>
                <span class="badge">Agent</span>
                <a href="/api/v1/browser/docs">API Docs →</a>
                <span class="status">● Ready</span>
            </div>

            <div class="task-card">
                <h3>📊 Task 3: SEC 10-K Extraction</h3>
                <p>Hybrid rule+LLM structured extraction from SEC filings</p>
                <span class="badge">Pipeline</span>
                <a href="/api/v1/sec/docs">API Docs →</a>
                <span class="status">● Ready</span>
            </div>

            <hr style="border-color: #334155; margin: 2rem 0;">
            <p style="font-size: 0.875rem;">
                <a href="/health">Health</a> ·
                <a href="/metrics">Metrics</a> ·
                <a href="/api/v1/models">Models</a> ·
                <a href="/docs">API Docs</a>
            </p>
        </body>
        </html>
        """,
        status_code=200,
    )


@app.get("/task1", response_class=HTMLResponse, tags=["UI"])
async def task1_page(request: Request):
    """CI/CD Skills runner UI."""
    models = list_available_models()
    if templates:
        return templates.TemplateResponse(request, "task1.html", {"models": models})
    return HTMLResponse("<h1>task1.html not found</h1>", status_code=404)


@app.get("/task2", response_class=HTMLResponse, tags=["UI"])
async def task2_page(request: Request):
    """Browser Agent runner UI."""
    models = list_available_models()
    if templates:
        return templates.TemplateResponse(request, "task2.html", {"models": models})
    return HTMLResponse("<h1>task2.html not found</h1>", status_code=404)


@app.get("/task3", response_class=HTMLResponse, tags=["UI"])
async def task3_page(request: Request):
    """SEC 10-K extraction UI."""
    models = list_available_models()
    if templates:
        return templates.TemplateResponse(request, "task3.html", {"models": models})
    return HTMLResponse("<h1>task3.html not found</h1>", status_code=404)


# --- Task Routers (will be imported as modules are built) ---

# Task 1: CI/CD Skills
try:
    from src.task1_cicd.router import router as task1_router
    app.include_router(task1_router, prefix="/api/v1/skills", tags=["Task 1: CI/CD Skills"])
except ImportError:
    pass

# Task 2: Browser Agent
try:
    from src.task2_browser.router import router as task2_router
    app.include_router(task2_router, prefix="/api/v1/browser", tags=["Task 2: Browser Agent"])
except ImportError:
    pass

# Task 3: SEC 10-K
try:
    from src.task3_sec.router import router as task3_router
    app.include_router(task3_router, prefix="/api/v1/sec", tags=["Task 3: SEC 10-K"])
except ImportError:
    pass

# Foundry platform spine (jobs, packs, metrics)
try:
    from src.foundry.router import router as foundry_router
    app.include_router(foundry_router, prefix="/api/v1/foundry", tags=["Foundry"])
except ImportError:
    pass
