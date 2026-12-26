"""Unit tests for POST /api/v1/incidents/{id}/triage and GET /api/v1/incidents/{id}."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest

from backend.agent.nodes import AgentDependencies
from backend.agent.state import EvidenceCitation, MCPToolChoice, RCAReport
from backend.app.api.triage import get_agent_dependencies
from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.services.retrieval import HybridRetriever, RetrievedChunk
from backend.db.pool import get_db_pool
from backend.mcp_server.server import mcp_server


@pytest.mark.unit
async def test_post_triage_endpoint_triggers_workflow_and_returns_timeline() -> None:
    incident_id = uuid4()
    run_id = uuid4()
    now = datetime(2026, 12, 26, 15, 0, 0, tzinfo=UTC)

    conn = MagicMock()
    conn.fetchrow = AsyncMock(
        side_effect=[
            {
                "id": incident_id,
                "fingerprint": "f" * 64,
                "title": "[redis] RedisOutOfMemoryError",
                "service": "session-gateway",
                "environment": "production",
                "severity": "sev1",
                "status": "open",
            },
            {"id": run_id, "created_at": now},
        ]
    )
    conn.fetch = AsyncMock(return_value=[])
    conn.execute = AsyncMock()
    tx_ctx = MagicMock()
    tx_ctx.__aenter__ = AsyncMock(return_value=None)
    tx_ctx.__aexit__ = AsyncMock(return_value=False)
    conn.transaction.return_value = tx_ctx
    acq_ctx = MagicMock()
    acq_ctx.__aenter__ = AsyncMock(return_value=conn)
    acq_ctx.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value = acq_ctx

    mock_retriever = MagicMock(spec=HybridRetriever)
    mock_retriever.search = AsyncMock(
        return_value=[
            RetrievedChunk(
                id=uuid4(),
                source_path="runbooks/02_redis_oom.md",
                title="Runbook: Redis Out of Memory (OOM) Saturation",
                section="Root Cause",
                chunk_index=1,
                service_tags=["session-gateway", "redis"],
                content="noeviction and missing TTL cause OOM.",
                metadata={},
                rrf_score=2.0 / 61.0,
                vec_rank=1,
                fts_rank=1,
                cosine_similarity=0.90,
                fts_score=0.55,
            )
        ]
    )
    mock_generate = AsyncMock(
        side_effect=[
            SimpleNamespace(
                parsed=MCPToolChoice(
                    action="finish",
                    rationale="Runbook and logs clearly identify Redis OOM.",
                )
            ),
            SimpleNamespace(
                parsed=RCAReport(
                    root_cause="Redis maxmemory OOM with noeviction policy.",
                    confidence=0.91,
                    is_sufficient_evidence=True,
                    evidence_summary=[
                        EvidenceCitation(
                            source_type="runbook",
                            source_ref="Runbook: Redis Out of Memory (OOM) Saturation",
                            excerpt="noeviction and missing TTL cause OOM.",
                        )
                    ],
                    recommended_actions=["Restore SESSION_TTL_SECONDS on sess:* keys."],
                )
            ),
        ]
    )
    deps = AgentDependencies(
        settings=Settings(_env_file=None),
        retriever=mock_retriever,
        mcp_server=mcp_server,
        gemini_client=SimpleNamespace(
            aio=SimpleNamespace(models=SimpleNamespace(generate_content=mock_generate))
        ),
    )

    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[get_db_pool] = lambda: pool
    app.dependency_overrides[get_agent_dependencies] = lambda: deps

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(f"/api/v1/incidents/{incident_id}/triage")
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    body = resp.json()
    assert body["triage_run_id"] == str(run_id)
    assert body["status"] == "completed"
    assert body["root_cause"] == "Redis maxmemory OOM with noeviction policy."
    assert len(body["timeline_events"]) == 4


@pytest.mark.unit
async def test_get_incident_detail_returns_incident_and_404_when_missing() -> None:
    incident_id = uuid4()
    run_id = uuid4()
    now = datetime(2026, 12, 26, 15, 0, 0, tzinfo=UTC)

    conn = MagicMock()
    conn.fetchrow = AsyncMock(
        side_effect=[
            {
                "id": incident_id,
                "fingerprint": "a" * 64,
                "title": "[checkout-api] PoolTimeoutError",
                "service": "checkout-api",
                "environment": "production",
                "severity": "sev1",
                "status": "open",
                "first_seen_at": now,
                "last_seen_at": now,
                "event_count": 12,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": run_id,
                "incident_id": incident_id,
                "fingerprint": "a" * 64,
                "status": "completed",
                "tool_calls_count": 1,
                "retrieval_confidence": 0.89,
                "root_cause": "DB pool exhaustion",
                "evidence_summary": json.dumps([]),
                "recommended_actions": json.dumps(["Kill blocking pid"]),
                "timeline_events": json.dumps(
                    [
                        {
                            "step": "classify_incident",
                            "status": "completed",
                            "timestamp": now.isoformat(),
                            "detail": "Classified incident",
                            "metadata": {},
                        }
                    ]
                ),
                "fallback_reason": None,
                "started_at": now,
                "completed_at": now,
                "latency_ms": 420,
                "created_at": now,
            },
            None,
        ]
    )
    acq_ctx = MagicMock()
    acq_ctx.__aenter__ = AsyncMock(return_value=conn)
    acq_ctx.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value = acq_ctx

    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[get_db_pool] = lambda: pool

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            ok_resp = await client.get(f"/api/v1/incidents/{incident_id}")
            missing_resp = await client.get(f"/api/v1/incidents/{uuid4()}")
    finally:
        app.dependency_overrides.clear()

    assert ok_resp.status_code == 200
    data = ok_resp.json()
    assert data["id"] == str(incident_id)
    assert data["latest_triage_run"]["triage_run_id"] == str(run_id)
    assert data["timeline_events"][0]["step"] == "classify_incident"

    assert missing_resp.status_code == 404


@pytest.mark.unit
async def test_post_triage_returns_409_when_incident_already_triaging() -> None:
    incident_id = uuid4()
    conn = MagicMock()
    conn.fetchrow = AsyncMock(
        return_value={
            "id": incident_id,
            "fingerprint": "a" * 64,
            "title": "Active triage",
            "service": "checkout-api",
            "environment": "production",
            "severity": "sev1",
            "status": "triaging",
        }
    )
    tx_ctx = MagicMock()
    tx_ctx.__aenter__ = AsyncMock(return_value=None)
    tx_ctx.__aexit__ = AsyncMock(return_value=False)
    conn.transaction.return_value = tx_ctx
    acq_ctx = MagicMock()
    acq_ctx.__aenter__ = AsyncMock(return_value=conn)
    acq_ctx.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value = acq_ctx

    deps = AgentDependencies(
        settings=Settings(_env_file=None),
        retriever=MagicMock(spec=HybridRetriever),
        mcp_server=mcp_server,
        gemini_client=MagicMock(),
    )
    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[get_db_pool] = lambda: pool
    app.dependency_overrides[get_agent_dependencies] = lambda: deps

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(f"/api/v1/incidents/{incident_id}/triage")
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 409
