"""Unit tests for configuration, connection helpers, Redis queue wrapper, and /healthz."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest

from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.services.embeddings import build_gemini_http_options
from backend.app.services.redis_client import RedisQueueClient
from backend.db.pool import check_db_health


@pytest.mark.unit
def test_settings_defaults_and_secret_validation() -> None:
    settings = Settings(_env_file=None)

    assert settings.llm_provider == "gemini"
    assert settings.llm_model == "gemini-2.5-flash"
    assert settings.embedding_model == "gemini-embedding-001"
    assert settings.embedding_dim == 768
    assert settings.agent_node_timeout_seconds == 30
    assert settings.cors_origins_list == ["http://localhost:3000"]

    http_opts = build_gemini_http_options(30)
    assert http_opts.timeout == 15000
    assert http_opts.retry_options is not None
    assert http_opts.retry_options.attempts == 4
    assert 429 in (http_opts.retry_options.http_status_codes or [])
    assert 503 in (http_opts.retry_options.http_status_codes or [])
    assert build_gemini_http_options(1).timeout == 1000

    with pytest.raises(ValueError, match="DATABASE_URL"):
        settings.require_database_url()
    with pytest.raises(ValueError, match="REDIS_URL"):
        settings.require_redis_url()
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        settings.require_gemini_api_key()
    with pytest.raises(ValueError, match="db_pool_min_size"):
        Settings(_env_file=None, db_pool_min_size=12, db_pool_max_size=5)
    with pytest.raises(ValueError, match="embedding_dim"):
        Settings(_env_file=None, embedding_dim=1536)


@pytest.mark.unit
async def test_redis_queue_client_deduplicates_batch_and_pings() -> None:
    mock_redis = MagicMock()
    mock_redis.rpush = AsyncMock(return_value=2)
    mock_redis.ping = AsyncMock(return_value=True)
    mock_redis.aclose = AsyncMock()

    client = RedisQueueClient(client=mock_redis, key_prefix="triage")
    shared_id = uuid4()
    other_id = uuid4()

    pushed = await client.enqueue_incidents([shared_id, shared_id, other_id])
    assert pushed == 2
    mock_redis.rpush.assert_awaited_once_with(
        "triage:triage_queue",
        str(shared_id),
        str(other_id),
    )
    assert await client.ping() is True

    await client.close()
    mock_redis.aclose.assert_awaited_once()


@pytest.mark.unit
async def test_check_db_health_handles_success_and_error() -> None:
    assert await check_db_health(None) is False

    ok_conn = MagicMock()
    ok_conn.fetchval = AsyncMock(return_value=1)
    ok_ctx = MagicMock()
    ok_ctx.__aenter__ = AsyncMock(return_value=ok_conn)
    ok_ctx.__aexit__ = AsyncMock(return_value=False)
    ok_pool = MagicMock()
    ok_pool.acquire.return_value = ok_ctx
    assert await check_db_health(ok_pool) is True

    failing_pool = MagicMock()
    failing_pool.acquire.side_effect = RuntimeError("db down")
    assert await check_db_health(failing_pool) is False


@pytest.mark.unit
async def test_healthz_endpoint_returns_200_when_healthy_and_503_when_degraded() -> None:
    app = create_app(Settings(_env_file=None))

    ok_conn = MagicMock()
    ok_conn.fetchval = AsyncMock(return_value=1)
    ok_ctx = MagicMock()
    ok_ctx.__aenter__ = AsyncMock(return_value=ok_conn)
    ok_ctx.__aexit__ = AsyncMock(return_value=False)
    ok_pool = MagicMock()
    ok_pool.acquire.return_value = ok_ctx

    ok_redis = MagicMock(spec=RedisQueueClient)
    ok_redis.ping = AsyncMock(return_value=True)

    app.state.db_pool = ok_pool
    app.state.redis_client = ok_redis

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        healthy_resp = await client.get("/healthz")
        assert healthy_resp.status_code == 200
        assert healthy_resp.json() == {"status": "ok", "database": "up", "redis": "up"}

        ok_redis.ping = AsyncMock(return_value=False)
        degraded_resp = await client.get("/healthz")
        assert degraded_resp.status_code == 503
        assert degraded_resp.json() == {
            "status": "degraded",
            "database": "up",
            "redis": "down",
        }
