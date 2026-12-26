"""Async PostgreSQL connection pool with pgvector codec registration."""

from __future__ import annotations

import logging

import asyncpg
from fastapi import Request
from pgvector.asyncpg import register_vector

from backend.app.config import Settings

logger = logging.getLogger(__name__)


async def _init_connection(conn: asyncpg.Connection) -> None:
    """Register pgvector binary/text codecs on every pool connection."""
    await register_vector(conn)


async def create_db_pool(settings: Settings) -> asyncpg.Pool:
    """Create an asyncpg connection pool configured for PostgreSQL 16 + pgvector."""
    dsn = settings.require_database_url()
    timeout_seconds = settings.db_statement_timeout_ms / 1000.0
    return await asyncpg.create_pool(
        dsn=dsn,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        timeout=5.0,
        command_timeout=timeout_seconds,
        init=_init_connection,
    )


async def close_db_pool(pool: asyncpg.Pool | None) -> None:
    """Gracefully close an asyncpg connection pool if initialized."""
    if pool is not None:
        await pool.close()


async def check_db_health(pool: asyncpg.Pool | None) -> bool:
    """Verify PostgreSQL connectivity via a bounded SELECT 1 query."""
    if pool is None:
        return False
    try:
        async with pool.acquire(timeout=2.0) as conn:
            result = await conn.fetchval("SELECT 1", timeout=2.0)
        return result == 1
    except Exception as exc:
        logger.warning("Database health probe failed: %s", type(exc).__name__)
        return False


def get_db_pool(request: Request) -> asyncpg.Pool:
    """FastAPI dependency returning the app-level asyncpg pool."""
    pool: asyncpg.Pool | None = getattr(request.app.state, "db_pool", None)
    if pool is None:
        msg = "Database pool is not initialized."
        raise RuntimeError(msg)
    return pool
