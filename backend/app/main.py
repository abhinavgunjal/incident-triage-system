"""FastAPI application factory, lifespan lifecycle, and health check endpoint."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware

from backend.app.api.ingest import router as ingest_router
from backend.app.config import Settings, get_settings
from backend.app.models.incident import HealthResponse
from backend.app.services.redis_client import RedisQueueClient
from backend.db.pool import check_db_health, close_db_pool, create_db_pool


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage async PostgreSQL pool and Redis client across app startup/shutdown."""
    settings: Settings = app.state.settings
    app.state.db_pool = await create_db_pool(settings)
    app.state.redis_client = RedisQueueClient.from_settings(settings)
    try:
        yield
    finally:
        await app.state.redis_client.close()
        await close_db_pool(app.state.db_pool)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construct and configure the FastAPI application."""
    resolved_settings = settings or get_settings()
    app = FastAPI(
        title="Incident and Log Triage System",
        version="0.1.0",
        lifespan=_lifespan,
    )
    app.state.settings = resolved_settings
    app.state.db_pool = None
    app.state.redis_client = None

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )

    @app.get("/healthz", response_model=HealthResponse, tags=["health"])
    async def healthz(request: Request, response: Response) -> HealthResponse:
        db_ok = await check_db_health(request.app.state.db_pool)
        redis_client: RedisQueueClient | None = request.app.state.redis_client
        redis_ok = await redis_client.ping() if redis_client is not None else False
        all_ok = db_ok and redis_ok
        if not all_ok:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(
            status="ok" if all_ok else "degraded",
            database="up" if db_ok else "down",
            redis="up" if redis_ok else "down",
        )

    app.include_router(ingest_router, prefix="/api/v1")
    return app
