"""Async PostgreSQL connection pool with pgvector codec registration."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import asyncpg
from fastapi import Request
from pgvector.asyncpg import register_vector

from backend.app.config import Settings

logger = logging.getLogger(__name__)


def build_asyncpg_migration_url(raw_url: str) -> tuple[str, dict[str, Any]]:
    """Convert postgresql:// DSN to SQLAlchemy postgresql+asyncpg:// with SSL mapping."""
    parts = urlsplit(raw_url.strip())
    scheme = parts.scheme
    async_scheme = "postgresql+asyncpg" if scheme in {"postgres", "postgresql"} else scheme

    connect_args: dict[str, Any] = {}
    filtered_query: list[tuple[str, str]] = []
    for key, val in parse_qsl(parts.query, keep_blank_values=True):
        key_lower = key.lower()
        if key_lower == "sslmode":
            if val.lower() in {"require", "verify-ca", "verify-full"}:
                connect_args["ssl"] = "require"
            elif val.lower() == "disable":
                connect_args["ssl"] = False
            continue
        if key_lower == "channel_binding":
            continue
        filtered_query.append((key, val))

    rebuilt = urlunsplit(
        (async_scheme, parts.netloc, parts.path, urlencode(filtered_query), parts.fragment)
    )
    return rebuilt, connect_args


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
