"""Unit tests for Production Upgrade 1: Alembic, Alertmanager v4, Lifecycle/Verdict, Rate Limit."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import asyncpg
import httpx
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.services.fingerprint import compute_fingerprint
from backend.app.services.redis_client import RedisQueueClient, get_redis_client
from backend.db.pool import build_asyncpg_migration_url, get_db_pool

ROOT_DIR = Path(__file__).resolve().parents[2]


def _make_async_pool(
    *,
    fetch_return: object = None,
    fetchrow_side_effect: object = None,
    fetchrow_return: object = None,
    execute_side_effect: object = None,
) -> tuple[MagicMock, MagicMock]:
    conn = MagicMock()
    if fetch_return is not None:
        conn.fetch = AsyncMock(return_value=fetch_return)
    else:
        conn.fetch = AsyncMock(return_value=[])
    if fetchrow_side_effect is not None:
        conn.fetchrow = AsyncMock(side_effect=fetchrow_side_effect)
    else:
        conn.fetchrow = AsyncMock(return_value=fetchrow_return)
    if execute_side_effect is not None:
        conn.execute = AsyncMock(side_effect=execute_side_effect)
    else:
        conn.execute = AsyncMock()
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


def _alertmanager_payload(*, alert_status: str = "firing") -> dict[str, object]:
    return {
        "version": "4",
        "groupKey": '{}:{alertname="DBPoolExhausted",service="checkout-api"}',
        "status": alert_status,
        "receiver": "triage-webhook",
        "alerts": [
            {
                "status": alert_status,
                "labels": {
                    "alertname": "DBPoolExhausted",
                    "service": "checkout-api",
                    "severity": "critical",
                    "environment": "production",
                },
                "annotations": {
                    "summary": "Checkout API asyncpg pool exhausted",
                    "description": "20/20 DB pool connections active with 45 waiting.",
                },
                "fingerprint": "am-987654abcdef",
                "startsAt": "2026-12-27T12:00:00Z",
            }
        ],
    }


@pytest.mark.unit
def test_alembic_migrations_chain_and_asyncpg_ssl_url_conversion() -> None:
    cfg = Config(str(ROOT_DIR / "alembic.ini"))
    script = ScriptDirectory.from_config(cfg)
    revs = list(script.walk_revisions())
    assert [r.revision for r in revs] == ["0002", "0001"]
    assert revs[0].down_revision == "0001"

    m001 = (
        ROOT_DIR / "backend" / "db" / "migrations" / "versions" / "0001_initial_schema.py"
    ).read_text(encoding="utf-8")
    m002 = (
        ROOT_DIR
        / "backend"
        / "db"
        / "migrations"
        / "versions"
        / "0002_lifecycle_and_verdicts.py"
    ).read_text(encoding="utf-8")

    assert "CREATE EXTENSION IF NOT EXISTS vector" in m001
    assert "idx_runbook_chunks_embedding_hnsw" in m001
    for expected in (
        "acknowledged_at",
        "resolved_at",
        "external_fingerprint",
        "human_verdict",
        "verdict_note",
        "verdict_at",
        "input_tokens",
        "output_tokens",
        "acknowledged",
    ):
        assert expected in m002

    converted, args = build_asyncpg_migration_url(
        "postgresql://user:pass@ep-cool.neon.tech/neondb?sslmode=require&channel_binding=require"
    )
    assert converted == "postgresql+asyncpg://user:pass@ep-cool.neon.tech/neondb"
    assert args == {"ssl": "require"}


@pytest.mark.unit
async def test_alertmanager_webhook_firing_duplicate_retry_resolved_and_secret() -> None:
    incident_id = uuid4()
    expected_fp = compute_fingerprint(
        service="checkout-api",
        environment="production",
        error_type="DBPoolExhausted",
        message="20/20 DB pool connections active with 45 waiting.",
        stack_trace=None,
    )
    pool, conn = _make_async_pool(
        fetchrow_side_effect=[
            # 1st firing: active external lookup -> None, then ingest upsert -> is_new=True
            None,
            {
                "id": incident_id,
                "fingerprint": expected_fp,
                "service": "checkout-api",
                "severity": "sev1",
                "status": "open",
                "event_count": 1,
                "is_new": True,
            },
            # 2nd firing retry: active external lookup -> open, then ingest upsert -> is_new=False
            {"id": incident_id, "fingerprint": expected_fp, "status": "open"},
            {
                "id": incident_id,
                "fingerprint": expected_fp,
                "service": "checkout-api",
                "severity": "sev1",
                "status": "open",
                "event_count": 2,
                "is_new": False,
            },
        ],
        fetch_return=[{"id": incident_id}],
    )

    redis_client = MagicMock(spec=RedisQueueClient)
    redis_client.enqueue_incidents = AsyncMock(return_value=1)
    redis_client.check_rate_limit = AsyncMock(return_value=(True, 60))

    # Test secret enforcement first
    test_secret = "unit-test-hmac-value"  # noqa: S105
    secured_app = create_app(Settings(_env_file=None, webhook_secret=test_secret))
    secured_app.dependency_overrides[get_db_pool] = lambda: pool
    secured_app.dependency_overrides[get_redis_client] = lambda: redis_client

    try:
        transport = httpx.ASGITransport(app=secured_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            unauth = await client.post(
                "/api/v1/webhooks/alertmanager",
                json=_alertmanager_payload(),
            )
            assert unauth.status_code == 401

            first = await client.post(
                "/api/v1/webhooks/alertmanager",
                headers={"X-Webhook-Secret": test_secret},
                json=_alertmanager_payload(),
            )
            assert first.status_code == 200
            first_body = first.json()
            assert first_body["firing_ingested"] == 1
            assert first_body["incidents_created"] == 1
            assert first_body["incident_ids"] == [str(incident_id)]

            retry = await client.post(
                "/api/v1/webhooks/alertmanager",
                headers={"X-Webhook-Secret": test_secret},
                json=_alertmanager_payload(),
            )
            assert retry.status_code == 200
            retry_body = retry.json()
            assert retry_body["firing_ingested"] == 1
            assert retry_body["incidents_created"] == 0

            resolved = await client.post(
                "/api/v1/webhooks/alertmanager",
                headers={"X-Webhook-Secret": test_secret},
                json=_alertmanager_payload(alert_status="resolved"),
            )
            assert resolved.status_code == 200
            res_body = resolved.json()
            assert res_body["incidents_resolved"] == 1
            assert res_body["incident_ids"] == [str(incident_id)]
    finally:
        secured_app.dependency_overrides.clear()

    # Redis queue only pushed once for the initial firing incident, never for duplicate retry
    redis_client.enqueue_incidents.assert_awaited_once_with([incident_id])
    assert conn.execute.await_count >= 2


@pytest.mark.unit
async def test_incident_lifecycle_status_verdict_and_filtered_list() -> None:
    now = datetime(2026, 12, 27, 12, 5, 0, tzinfo=UTC)
    inc_id = uuid4()
    run_id = uuid4()

    pool, conn = _make_async_pool(
        fetchrow_side_effect=[
            # PATCH /status open -> acknowledged
            {
                "id": inc_id,
                "fingerprint": "a" * 64,
                "status": "open",
                "acknowledged_at": None,
                "resolved_at": None,
            },
            {
                "id": inc_id,
                "status": "acknowledged",
                "acknowledged_at": now,
                "resolved_at": None,
                "updated_at": now,
            },
            # PATCH /status resolved -> acknowledged (409 rejected)
            {
                "id": inc_id,
                "fingerprint": "a" * 64,
                "status": "resolved",
                "acknowledged_at": now,
                "resolved_at": now,
            },
            # POST /verdict -> confirmed
            {"id": inc_id},
            {
                "id": run_id,
                "incident_id": inc_id,
                "human_verdict": "confirmed",
                "verdict_note": "Verified blocking pid 41892.",
                "verdict_at": now,
            },
            # POST /verdict when no triage run exists (409)
            {"id": inc_id},
            None,
        ],
        fetch_return=[
            {
                "id": inc_id,
                "fingerprint": "a" * 64,
                "title": "[checkout-api] PoolTimeoutError",
                "service": "checkout-api",
                "environment": "production",
                "severity": "sev1",
                "status": "acknowledged",
                "event_count": 5,
                "first_seen_at": now,
                "last_seen_at": now,
                "acknowledged_at": now,
                "resolved_at": None,
                "created_at": now,
                "latest_triage_status": "completed",
                "latest_root_cause": "DB pool exhaustion",
                "latest_fallback_reason": None,
                "latest_tool_calls_count": 2,
                "latest_retrieval_confidence": 0.85,
                "human_verdict": "confirmed",
            }
        ],
    )

    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[get_db_pool] = lambda: pool

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            ack_resp = await client.patch(
                f"/api/v1/incidents/{inc_id}/status",
                json={"status": "acknowledged"},
            )
            assert ack_resp.status_code == 200
            assert ack_resp.json()["status"] == "acknowledged"
            assert ack_resp.json()["acknowledged_at"] is not None

            invalid_ack = await client.patch(
                f"/api/v1/incidents/{inc_id}/status",
                json={"status": "acknowledged"},
            )
            assert invalid_ack.status_code == 409

            verdict_resp = await client.post(
                f"/api/v1/incidents/{inc_id}/verdict",
                json={"verdict": "confirmed", "note": "Verified blocking pid 41892."},
            )
            assert verdict_resp.status_code == 200
            v_body = verdict_resp.json()
            assert v_body["human_verdict"] == "confirmed"
            assert v_body["triage_run_id"] == str(run_id)

            no_run_resp = await client.post(
                f"/api/v1/incidents/{inc_id}/verdict",
                json={"verdict": "overridden"},
            )
            assert no_run_resp.status_code == 409

            filtered = await client.get(
                "/api/v1/incidents?status=acknowledged&service=checkout-api&severity=sev1"
            )
            assert filtered.status_code == 200
            f_body = filtered.json()
            assert f_body["count"] == 1
            assert f_body["incidents"][0]["human_verdict"] == "confirmed"
            assert f_body["incidents"][0]["acknowledged_at"] is not None
            assert conn.fetch.await_args.args[2:] == ("acknowledged", "checkout-api", "sev1")

            # Verify UniqueViolationError when reopening returns 409 cleanly
            conn.fetchrow = AsyncMock(
                side_effect=[
                    {
                        "id": inc_id,
                        "fingerprint": "a" * 64,
                        "status": "resolved",
                        "acknowledged_at": now,
                        "resolved_at": now,
                    },
                    asyncpg.UniqueViolationError("duplicate key value violates unique index"),
                ]
            )
            conflict_reopen = await client.patch(
                f"/api/v1/incidents/{inc_id}/status",
                json={"status": "open"},
            )
            assert conflict_reopen.status_code == 409
    finally:
        app.dependency_overrides.clear()


@pytest.mark.unit
async def test_redis_rate_limiting_429_fail_open_and_security_headers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 1) Direct fixed-window counter unit check (INCR + EXPIRE on hit 1, INCR only on hit 2+)
    mock_redis_raw = MagicMock()
    mock_redis_raw.incr = AsyncMock(side_effect=[1, 2, 3])
    mock_redis_raw.expire = AsyncMock(return_value=True)
    rl_client = RedisQueueClient(client=mock_redis_raw, key_prefix="triage")

    ok1, _ = await rl_client.check_rate_limit(bucket="simulate:1.2.3.4", limit=2)
    ok2, _ = await rl_client.check_rate_limit(bucket="simulate:1.2.3.4", limit=2)
    ok3, retry3 = await rl_client.check_rate_limit(bucket="simulate:1.2.3.4", limit=2)
    assert (ok1, ok2, ok3) == (True, True, False)
    assert retry3 >= 1
    mock_redis_raw.expire.assert_awaited_once()

    # 2) Middleware end-to-end: 429 on limit exceeded, security headers, fail-open on Redis error
    inc_id = uuid4()
    pool, _ = _make_async_pool(
        fetchrow_return={
            "id": inc_id,
            "fingerprint": "e" * 64,
            "service": "payment-worker",
            "severity": "sev2",
            "status": "open",
            "event_count": 20,
            "is_new": True,
        }
    )
    rl_client.enqueue_incidents = AsyncMock(return_value=1)  # type: ignore[method-assign]

    app = create_app(Settings(_env_file=None, rate_limit_per_minute=2))
    app.dependency_overrides[get_db_pool] = lambda: pool
    app.dependency_overrides[get_redis_client] = lambda: rl_client

    # Reset side_effect for HTTP tests: allow, allow, block (429), then fail-open on error
    mock_redis_raw.incr = AsyncMock(
        side_effect=[1, 2, 3, ConnectionError("upstash temporary timeout")]
    )
    mock_redis_raw.expire = AsyncMock(return_value=True)

    try:
        transport = httpx.ASGITransport(app=app)
        with caplog.at_level(logging.WARNING):
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                r1 = await client.post("/api/v1/simulate/dns_timeout?seed=1")
                r2 = await client.post("/api/v1/simulate/dns_timeout?seed=2")
                r3 = await client.post("/api/v1/simulate/dns_timeout?seed=3")
                r4 = await client.post("/api/v1/simulate/dns_timeout?seed=4")
                health_read = await client.get("/healthz")
    finally:
        app.dependency_overrides.clear()

    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r3.status_code == 429
    assert int(r3.headers["retry-after"]) >= 1
    assert r3.headers["x-content-type-options"] == "nosniff"
    assert r3.headers["x-frame-options"] == "DENY"
    assert r3.headers["referrer-policy"] == "strict-origin-when-cross-origin"

    # Fail-open succeeded with 201 and logged warning when Redis errored
    assert r4.status_code == 201
    assert any("failing open" in rec.message.lower() for rec in caplog.records)

    # Read endpoints also carry standard security headers
    assert health_read.headers["x-content-type-options"] == "nosniff"
    assert health_read.headers["x-frame-options"] == "DENY"
