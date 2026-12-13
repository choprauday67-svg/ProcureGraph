"""Async PostgreSQL engine (SQLAlchemy/asyncpg) + LangGraph AsyncPostgresSaver (psycopg pool)."""
from __future__ import annotations

import logging
import ssl
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings

log = logging.getLogger(__name__)

_engine: Optional[AsyncEngine] = None
_sessionmaker: Optional[async_sessionmaker[AsyncSession]] = None
_pool: Optional[AsyncConnectionPool] = None
_saver: Optional[AsyncPostgresSaver] = None


def get_engine() -> AsyncEngine:
    global _engine, _sessionmaker
    if _engine is None:
        settings = get_settings()
        connect_args: dict = {}
        if settings.db_requires_ssl:
            connect_args["ssl"] = ssl.create_default_context()
        # Neon's pooler (PgBouncer) doesn't support prepared statement caching across sessions.
        connect_args["statement_cache_size"] = 0
        _engine = create_async_engine(
            settings.sqlalchemy_dsn,
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=5,
            pool_recycle=300,
            connect_args=connect_args,
        )
        _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def session_factory() -> async_sessionmaker[AsyncSession]:
    get_engine()
    assert _sessionmaker is not None
    return _sessionmaker


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Transactional scope: commits on success, rolls back on error."""
    async with session_factory()() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency."""
    async with session_scope() as session:
        yield session


async def ping_db() -> bool:
    try:
        async with get_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception as exc:  # pragma: no cover - surfaced via /health
        log.warning("DB ping failed: %s", exc)
        return False


# ---- LangGraph checkpointer --------------------------------------------
async def open_checkpointer() -> AsyncPostgresSaver:
    """Open the psycopg pool and create LangGraph's checkpoint tables if needed."""
    global _pool, _saver
    if _saver is not None:
        return _saver
    settings = get_settings()
    _pool = AsyncConnectionPool(
        conninfo=settings.psycopg_dsn,
        min_size=1,
        max_size=10,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
        check=AsyncConnectionPool.check_connection,
    )
    await _pool.open(wait=True, timeout=30)
    _saver = AsyncPostgresSaver(_pool)  # type: ignore[arg-type]
    await _saver.setup()
    log.info("LangGraph AsyncPostgresSaver ready")
    return _saver


def get_checkpointer() -> AsyncPostgresSaver:
    if _saver is None:
        raise RuntimeError("Checkpointer not initialised; app lifespan has not run")
    return _saver


async def close_db() -> None:
    global _pool, _saver, _engine
    if _pool is not None:
        await _pool.close()
        _pool, _saver = None, None
    if _engine is not None:
        await _engine.dispose()
        _engine = None
