"""Unit tests for POST /api/v1/logs/ingest and alert-storm deduplication."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import httpx
import pytest

from backend.app.api.ingest import UPSERT_ACTIVE_INCIDENT_SQL
from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.services.redis_client import RedisQueueClient, get_redis_client
from backend.db.pool import get_db_pool


def _make_mock_pool(fetchrow_side_effect: list[dict[str, object]]) -> tuple[MagicMock, MagicMock]:
    conn = MagicMock()
    conn.fetchrow = AsyncMock(side_effect=fetchrow_side_effect)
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
    return pool, conn


def _sample_log_payload() -> list[dict[str, object]]:
    return [
        {
            "occurred_at": datetime(2026, 12, 26, 14, 0, 0, tzinfo=UTC).isoformat(),
            "service": "checkout-api",
            "environment": "production",
            "level": "INFO",
            "trace_id": "tr-0001",
            "request_id": "req-0001",
            "error_type": None,
            "message": "POST /api/v1/orders HTTP 201",
            "stack_trace": None,
            "attributes": {"status_code": 201},
        },
        {
            "occurred_at": datetime(2026, 12, 26, 14, 0, 4, tzinfo=UTC).isoformat(),
            "service": "checkout-api",
            "environment": "production",
            "level": "WARN",
            "trace_id": "tr-0002",
            "request_id": "req-0002",
            "error_type": None,
            "message": "Slow query lock contention on orders",
            "stack_trace": None,
            "attributes": {"db_query_ms": 2100},
        },
        {
            "occurred_at": datetime(2026, 12, 26, 14, 0, 8, tzinfo=UTC).isoformat(),
            "service": "checkout-api",
            "environment": "production",
            "level": "ERROR",
            "trace_id": "tr-0003",
            "request_id": "req-0003",
            "error_type": "PoolTimeoutError",
            "message": (
                "Pool exhausted at 10.0.1.5:5432 for request "
                "550e8400-e29b-41d4-a716-446655440000"
            ),
            "stack_trace": 'File "/srv/checkout/db/pool.py", line 84, in acquire_conn',
            "attributes": {"status_code": 503},
        },
        {
            "occurred_at": datetime(2026, 12, 26, 14, 0, 10, tzinfo=UTC).isoformat(),
            "service": "checkout-api",
            "environment": "production",
            "level": "FATAL",
            "trace_id": "tr-0004",
            "request_id": "req-0004",
            "error_type": "PoolTimeoutError",
            "message": (
                "Pool exhausted at 10.0.1.9:5432 for request "
                "660e8400-e29b-41d4-a716-446655440099"
            ),
            "stack_trace": 'File "/srv/checkout/db/pool.py", line 87, in acquire_conn',
            "attributes": {"status_code": 503},
        },
    ]


@pytest.mark.unit
def test_upsert_sql_targets_partial_unique_active_fingerprint_index() -> None:
    expected_conflict = "ON CONFLICT (fingerprint) WHERE status IN ('open', 'triaging')"
    assert expected_conflict in UPSERT_ACTIVE_INCIDENT_SQL
    assert "DO UPDATE SET" in UPSERT_ACTIVE_INCIDENT_SQL


@pytest.mark.unit
async def test_ingest_deduplicates_storm_and_enqueues_only_new_incidents() -> None:
    incident_id = uuid4()
    pool, conn = _make_mock_pool(
        [
            {
                "id": incident_id,
                "fingerprint": "a" * 64,
                "service": "checkout-api",
                "severity": "sev1",
                "status": "open",
                "event_count": 2,
                "is_new": True,
            }
        ]
    )
    redis_client = MagicMock(spec=RedisQueueClient)
    redis_client.enqueue_incidents = AsyncMock(return_value=1)

    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[get_db_pool] = lambda: pool
    app.dependency_overrides[get_redis_client] = lambda: redis_client

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post("/api/v1/logs/ingest", json={"logs": _sample_log_payload()})
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 202
    body = resp.json()
    assert body["ingested_events"] == 4
    assert body["incidents_affected"] == 1
    assert body["incidents_created"] == 1
    assert body["incidents_queued"] == 1
    assert body["incidents"][0]["incident_id"] == str(incident_id)
    assert body["incidents"][0]["queued_for_triage"] is True

    # Only 1 incident upsert for the collapsed ERROR + FATAL burst (severity upgraded to sev1)
    assert conn.fetchrow.await_count == 1
    upsert_args = conn.fetchrow.await_args.args
    assert upsert_args[5] == "sev1"
    assert upsert_args[8] == 2

    # All 4 logs go into log_events; INFO/WARN have incident_id=None, ERROR/FATAL link to incident
    conn.executemany.assert_awaited_once()
    inserted_rows = conn.executemany.await_args.args[1]
    assert len(inserted_rows) == 4
    assert inserted_rows[0][0] is None
    assert inserted_rows[1][0] is None
    assert inserted_rows[2][0] == incident_id
    assert inserted_rows[3][0] == incident_id

    redis_client.enqueue_incidents.assert_awaited_once_with([incident_id])


@pytest.mark.unit
async def test_ingest_existing_active_incident_does_not_requeue_to_redis() -> None:
    existing_id = UUID("11111111-1111-1111-1111-111111111111")
    pool, _ = _make_mock_pool(
        [
            {
                "id": existing_id,
                "fingerprint": "b" * 64,
                "service": "checkout-api",
                "severity": "sev2",
                "status": "triaging",
                "event_count": 15,
                "is_new": False,
            }
        ]
    )
    redis_client = MagicMock(spec=RedisQueueClient)
    redis_client.enqueue_incidents = AsyncMock()

    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[get_db_pool] = lambda: pool
    app.dependency_overrides[get_redis_client] = lambda: redis_client

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/logs/ingest",
                json={"logs": [_sample_log_payload()[2]]},
            )
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 202
    body = resp.json()
    assert body["incidents_created"] == 0
    assert body["incidents_queued"] == 0
    assert body["incidents"][0]["is_new"] is False
    assert body["incidents"][0]["queued_for_triage"] is False
    redis_client.enqueue_incidents.assert_not_awaited()


@pytest.mark.unit
async def test_ingest_returns_503_if_redis_queue_fails_and_422_on_empty_batch() -> None:
    pool, _ = _make_mock_pool(
        [
            {
                "id": uuid4(),
                "fingerprint": "c" * 64,
                "service": "checkout-api",
                "severity": "sev2",
                "status": "open",
                "event_count": 1,
                "is_new": True,
            }
        ]
    )
    redis_client = MagicMock(spec=RedisQueueClient)
    redis_client.enqueue_incidents = AsyncMock(side_effect=ConnectionError("redis unreachable"))

    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[get_db_pool] = lambda: pool
    app.dependency_overrides[get_redis_client] = lambda: redis_client

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            bad_resp = await client.post("/api/v1/logs/ingest", json={"logs": []})
            assert bad_resp.status_code == 422

            fail_resp = await client.post(
                "/api/v1/logs/ingest",
                json={"logs": [_sample_log_payload()[2]]},
            )
            assert fail_resp.status_code == 503

            naive_log = dict(_sample_log_payload()[2])
            naive_log["occurred_at"] = "2026-12-26T14:00:08"
            naive_resp = await client.post("/api/v1/logs/ingest", json={"logs": [naive_log]})
            assert naive_resp.status_code == 422

            nul_log = dict(_sample_log_payload()[2])
            nul_log["message"] = "bad\x00msg"
            nul_resp = await client.post("/api/v1/logs/ingest", json={"logs": [nul_log]})
            assert nul_resp.status_code == 422
    finally:
        app.dependency_overrides.clear()
