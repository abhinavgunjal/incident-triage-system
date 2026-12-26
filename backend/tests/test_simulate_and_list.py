"""Unit tests for POST /api/v1/simulate/{scenario}, GET /api/v1/incidents, and CORS."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest

from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.services.redis_client import RedisQueueClient, get_redis_client
from backend.db.pool import get_db_pool


@pytest.mark.unit
async def test_simulate_scenario_ingests_burst_and_picks_primary_incident() -> None:
    catalog_id = uuid4()
    edge_id = uuid4()

    conn = MagicMock()
    conn.fetchrow = AsyncMock(
        side_effect=[
            # bad_deploy_502 emits both catalog-service FATAL and edge-proxy ERROR
            {
                "id": catalog_id,
                "fingerprint": "c" * 64,
                "service": "catalog-service",
                "severity": "sev1",
                "status": "open",
                "event_count": 1,
                "is_new": True,
            },
            {
                "id": edge_id,
                "fingerprint": "e" * 64,
                "service": "edge-proxy",
                "severity": "sev2",
                "status": "open",
                "event_count": 6,
                "is_new": True,
            },
        ]
    )
    conn.executemany = AsyncMock()
    tx_ctx = MagicMock()
    tx_ctx.__aenter__ = AsyncMock(return_value=None)
    tx_ctx.__aexit__ = AsyncMock(return_value=False)
    conn.transaction.return_value = tx_ctx
    acq_ctx = MagicMock()
    acq_ctx.__aenter__ = AsyncMock(return_value=conn)
    acq_ctx.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value = acq_ctx

    redis_client = MagicMock(spec=RedisQueueClient)
    redis_client.enqueue_incidents = AsyncMock(return_value=2)

    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[get_db_pool] = lambda: pool
    app.dependency_overrides[get_redis_client] = lambda: redis_client

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            ok_resp = await client.post("/api/v1/simulate/bad_deploy_502?seed=42")
            bad_resp = await client.post("/api/v1/simulate/nonexistent_scenario")
    finally:
        app.dependency_overrides.clear()

    assert ok_resp.status_code == 201
    body = ok_resp.json()
    assert body["scenario"] == "bad_deploy_502"
    assert body["incident_id"] == str(edge_id)
    assert body["event_count"] == 20
    assert body["incidents_affected"] == 2

    assert bad_resp.status_code == 422


@pytest.mark.unit
async def test_list_incidents_returns_bounded_rows_and_validates_limit() -> None:
    now = datetime(2026, 12, 26, 15, 30, 0, tzinfo=UTC)
    inc_id = uuid4()

    conn = MagicMock()
    conn.fetch = AsyncMock(
        return_value=[
            {
                "id": inc_id,
                "fingerprint": "a" * 64,
                "title": "[checkout-api] PoolTimeoutError",
                "service": "checkout-api",
                "environment": "production",
                "severity": "sev1",
                "status": "open",
                "event_count": 14,
                "first_seen_at": now,
                "last_seen_at": now,
                "created_at": now,
                "latest_triage_status": "completed",
                "latest_root_cause": "DB connection pool exhaustion",
                "latest_fallback_reason": None,
                "latest_tool_calls_count": 2,
                "latest_retrieval_confidence": 0.91,
            }
        ]
    )
    acq_ctx = MagicMock()
    acq_ctx.__aenter__ = AsyncMock(return_value=conn)
    acq_ctx.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value = acq_ctx

    app = create_app(
        Settings(_env_file=None, cors_origins="https://triage-ui.vercel.app,http://localhost:3000")
    )
    app.dependency_overrides[get_db_pool] = lambda: pool

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            list_resp = await client.get(
                "/api/v1/incidents?limit=10",
                headers={"Origin": "https://triage-ui.vercel.app"},
            )
            bad_limit_resp = await client.get("/api/v1/incidents?limit=100")
    finally:
        app.dependency_overrides.clear()

    assert list_resp.status_code == 200
    assert list_resp.headers["access-control-allow-origin"] == "https://triage-ui.vercel.app"
    payload = list_resp.json()
    assert payload["count"] == 1
    assert payload["incidents"][0]["id"] == str(inc_id)
    assert payload["incidents"][0]["latest_triage_status"] == "completed"
    assert conn.fetch.await_args.args[1] == 10

    assert bad_limit_resp.status_code == 422
