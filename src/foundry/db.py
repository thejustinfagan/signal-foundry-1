"""
SQLAlchemy 2.x async engine/session for Foundry persistence.

Default backend is SQLite via aiosqlite; DATABASE_URL may point at Postgres later.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from src.foundry.models import Base
from src.shared.logger import get_logger

logger = get_logger("foundry.db")

_engine: Optional[AsyncEngine] = None
_session_factory: Optional[async_sessionmaker[AsyncSession]] = None
_tables_ready: bool = False


def _ensure_sqlite_parent(database_url: str) -> None:
    """Create parent directory for SQLite file URLs."""
    # sqlite+aiosqlite:///./data/foundry.db  or  sqlite+aiosqlite:////abs/path
    if "sqlite" not in database_url:
        return
    # Split off query params
    path_part = database_url.split("///", 1)[-1].split("?", 1)[0]
    if not path_part or path_part == ":memory:":
        return
    parent = Path(path_part).expanduser().resolve().parent
    parent.mkdir(parents=True, exist_ok=True)


def get_engine(database_url: Optional[str] = None) -> AsyncEngine:
    """Return (and lazily create) the global async engine."""
    global _engine, _session_factory
    if _engine is not None:
        return _engine

    if database_url is None:
        from src.config import get_settings

        database_url = get_settings().database_url

    _ensure_sqlite_parent(database_url)
    _engine = create_async_engine(
        database_url,
        echo=False,
        future=True,
    )
    _session_factory = async_sessionmaker(
        _engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    logger.info("foundry_db_engine_created", url=_redact_url(database_url))
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the session factory, initializing the engine if needed."""
    if _session_factory is None:
        get_engine()
    assert _session_factory is not None
    return _session_factory


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield an async session (for FastAPI Depends-style usage)."""
    factory = get_session_factory()
    async with factory() as session:
        yield session


def _sqlite_add_missing_columns(sync_conn: Any) -> None:
    """Best-effort ALTER for new Phase 2 columns on existing SQLite DBs."""
    try:
        rows = sync_conn.exec_driver_sql("PRAGMA table_info(runs)").fetchall()
    except Exception:
        return
    if not rows:
        return
    existing = {r[1] for r in rows}  # column name
    alters = []
    if "input_json" not in existing:
        alters.append("ALTER TABLE runs ADD COLUMN input_json TEXT DEFAULT '{}'")
    if "worker_id" not in existing:
        alters.append("ALTER TABLE runs ADD COLUMN worker_id VARCHAR(64)")
    if "claimed_at" not in existing:
        alters.append("ALTER TABLE runs ADD COLUMN claimed_at DATETIME")
    for sql in alters:
        try:
            sync_conn.exec_driver_sql(sql)
            logger.info("foundry_db_migrated", sql=sql[:80])
        except Exception as e:
            logger.warning("foundry_db_migrate_skip", sql=sql[:60], error=str(e)[:120])


async def init_db(database_url: Optional[str] = None) -> None:
    """Create all tables if they do not exist; migrate SQLite columns when needed."""
    global _tables_ready
    engine = get_engine(database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Phase 2 column migrations (SQLite only; create_all does not ALTER)
        url = str(engine.url)
        if "sqlite" in url:
            await conn.run_sync(_sqlite_add_missing_columns)
    _tables_ready = True
    logger.info("foundry_db_tables_ready")


async def ensure_db_ready(database_url: Optional[str] = None) -> None:
    """Idempotent init for app lifespan and first-use from jobs/packs (tests)."""
    global _tables_ready
    if _tables_ready and _engine is not None:
        return
    await init_db(database_url)


async def close_db() -> None:
    """Dispose the engine (app shutdown)."""
    global _engine, _session_factory, _tables_ready
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None
        _tables_ready = False
        logger.info("foundry_db_engine_disposed")


def reset_db_state() -> None:
    """Reset module globals (tests only)."""
    global _engine, _session_factory, _tables_ready
    _engine = None
    _session_factory = None
    _tables_ready = False


def _redact_url(url: str) -> str:
    """Avoid logging credentials if a Postgres URL is used later."""
    if "@" in url and "://" in url:
        scheme, rest = url.split("://", 1)
        if "@" in rest:
            rest = rest.split("@", 1)[1]
            return f"{scheme}://***@{rest}"
    return url
