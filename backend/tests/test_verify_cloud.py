"""Unit tests for cloud verification readiness script without live credentials."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.config import Settings
from backend.scripts.verify_cloud import (
    verify_gemini,
    verify_postgres,
    verify_redis,
)


@pytest.mark.unit
async def test_verify_postgres_reports_pass_and_missing_tables() -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql://user:supersecret@neon.example/db",
    )

    conn = MagicMock()
    conn.fetchval = AsyncMock(
        side_effect=[
            True,  # pg_extension vector
            "incidents",
            "log_events",
            "runbook_chunks",
            "triage_runs",
            36,
            36,
        ]
    )
    acq_ctx = MagicMock()
    acq_ctx.__aenter__ = AsyncMock(return_value=conn)
    acq_ctx.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value = acq_ctx
    pool.close = AsyncMock()

    with patch("backend.scripts.verify_cloud.create_db_pool", AsyncMock(return_value=pool)):
        ok_res = await verify_postgres(settings)

    assert ok_res.passed is True
    assert "runbook_chunks=36 (embedded=36)" in ok_res.detail
    assert "supersecret" not in ok_res.detail

    conn.fetchval = AsyncMock(
        side_effect=[True, "incidents", None, "runbook_chunks", "triage_runs"]
    )
    with patch("backend.scripts.verify_cloud.create_db_pool", AsyncMock(return_value=pool)):
        missing_res = await verify_postgres(settings)

    assert missing_res.passed is False
    assert "log_events" in missing_res.detail


@pytest.mark.unit
async def test_verify_redis_and_gemini_mask_secrets_on_failure() -> None:
    settings = Settings(
        _env_file=None,
        redis_url="rediss://default:secretredis@upstash.example:6379",
        gemini_api_key="",
    )

    mock_client = MagicMock()
    mock_client.ping = AsyncMock(return_value=True)
    mock_client.close = AsyncMock()
    with patch(
        "backend.scripts.verify_cloud.RedisQueueClient.from_settings",
        return_value=mock_client,
    ):
        redis_res = await verify_redis(settings)

    assert redis_res.passed is True
    assert "secretredis" not in redis_res.detail

    gemini_fail = await verify_gemini(settings)
    assert gemini_fail.passed is False
    assert "ValueError" in gemini_fail.detail

    gemini_settings = Settings(_env_file=None, gemini_api_key="AIzaFakeKey")
    mock_genai_client = SimpleNamespace(
        aio=SimpleNamespace(
            models=SimpleNamespace(
                embed_content=AsyncMock(
                    return_value=SimpleNamespace(embeddings=[SimpleNamespace(values=[0.1] * 768)])
                ),
                generate_content=AsyncMock(return_value=SimpleNamespace(text="OK")),
            ),
            aclose=AsyncMock(),
        ),
        close=MagicMock(),
    )
    with patch("backend.scripts.verify_cloud.genai.Client", return_value=mock_genai_client):
        gemini_ok = await verify_gemini(gemini_settings)

    assert gemini_ok.passed is True
    assert "embedding_dim=768" in gemini_ok.detail
