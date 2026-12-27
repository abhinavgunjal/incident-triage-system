"""FastAPI application factory, lifespan lifecycle, and health check endpoint."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from google import genai

from backend.app.api.ingest import router as ingest_router
from backend.app.api.metrics import router as metrics_router
from backend.app.api.simulate import router as simulate_router
from backend.app.api.stream import router as stream_router
from backend.app.api.triage import router as triage_router
from backend.app.api.webhooks import router as webhooks_router
from backend.app.config import Settings, get_settings
from backend.app.middleware.security import SecurityHeadersMiddleware, WriteRateLimitMiddleware
from backend.app.models.incident import HealthResponse
from backend.app.observability.tracing import configure_tracing
from backend.app.services.embeddings import build_gemini_http_options
from backend.app.services.redis_client import RedisQueueClient
from backend.db.pool import check_db_health, close_db_pool, create_db_pool

logger = logging.getLogger(__name__)


async def _close_gemini_client(client: object | None) -> None:
    """Close async and sync transports on google-genai Client safely."""
    if client is None:
        return
    aio = getattr(client, "aio", None)
    if aio is not None and hasattr(aio, "aclose"):
        try:
            await aio.aclose()
        except Exception:
            logger.exception("Failed to close Gemini async client")
    if hasattr(client, "close"):
        try:
            client.close()
        except Exception:
            logger.exception("Failed to close Gemini sync client")


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage async PostgreSQL pool, Redis client, and Gemini client across lifespan."""
    settings: Settings = app.state.settings
    try:
        app.state.db_pool = await create_db_pool(settings)
        app.state.redis_client = RedisQueueClient.from_settings(settings)
        gemini_key = settings.gemini_api_key.get_secret_value().strip()
        if gemini_key:
            app.state.gemini_client = genai.Client(
                api_key=gemini_key,
                http_options=build_gemini_http_options(settings.agent_node_timeout_seconds),
            )
        yield
    finally:
        await _close_gemini_client(getattr(app.state, "gemini_client", None))
        app.state.gemini_client = None

        redis_client: RedisQueueClient | None = getattr(app.state, "redis_client", None)
        if redis_client is not None:
            try:
                await redis_client.close()
            except Exception:
                logger.exception("Failed to close Redis queue client")
            app.state.redis_client = None

        db_pool = getattr(app.state, "db_pool", None)
        if db_pool is not None:
            try:
                await close_db_pool(db_pool)
            except Exception:
                logger.exception("Failed to close PostgreSQL pool")
            app.state.db_pool = None


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construct and configure the FastAPI application."""
    configure_tracing()
    resolved_settings = settings or get_settings()
    app = FastAPI(
        title="Incident and Log Triage System",
        version="0.1.0",
        lifespan=_lifespan,
    )
    app.state.settings = resolved_settings
    app.state.db_pool = None
    app.state.redis_client = None
    app.state.gemini_client = None
    app.state.gemini_client_lock = asyncio.Lock()

    app.add_middleware(WriteRateLimitMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["Content-Type", "X-Webhook-Secret", "Last-Event-ID"],
    )

    @app.exception_handler(asyncpg.PostgresError)
    async def _handle_postgres_error(_: Request, exc: asyncpg.PostgresError) -> JSONResponse:
        logger.exception("Database operation failed: %s", type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Database operation unavailable."},
        )

    @app.exception_handler(TimeoutError)
    async def _handle_timeout_error(_: Request, exc: TimeoutError) -> JSONResponse:
        logger.warning("Request timed out waiting on dependency: %s", type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Dependency timed out."},
        )

    @app.exception_handler(RuntimeError)
    async def _handle_runtime_error(_: Request, exc: RuntimeError) -> JSONResponse:
        logger.exception("Runtime dependency unavailable: %s", type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Service dependency unavailable."},
        )

    @app.get(
        "/healthz",
        response_model=HealthResponse,
        tags=["health"],
        responses={503: {"description": "Database or Redis health probe failed."}},
    )
    async def healthz(request: Request, response: Response) -> HealthResponse:
        redis_client: RedisQueueClient | None = request.app.state.redis_client
        db_task = check_db_health(request.app.state.db_pool)
        redis_task = redis_client.ping() if redis_client is not None else asyncio.sleep(0, False)
        db_ok, redis_ok = await asyncio.gather(db_task, redis_task)
        all_ok = bool(db_ok and redis_ok)
        if not all_ok:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(
            status="ok" if all_ok else "degraded",
            database="up" if db_ok else "down",
            redis="up" if redis_ok else "down",
        )

    app.include_router(ingest_router, prefix="/api/v1")
    app.include_router(metrics_router, prefix="/api/v1")
    app.include_router(simulate_router, prefix="/api/v1")
    app.include_router(stream_router, prefix="/api/v1")
    app.include_router(triage_router, prefix="/api/v1")
    app.include_router(webhooks_router, prefix="/api/v1")
    return app
