"""Unit tests for live SSE triage streaming, replay, keepalives, and disconnect cleanup."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest

from backend.agent.graph import prepare_triage_stream, stream_incident_triage
from backend.agent.nodes import AgentDependencies
from backend.agent.state import EvidenceCitation, MCPToolChoice, RCAReport
from backend.app.api.triage import get_agent_dependencies
from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.services.retrieval import HybridRetriever, RetrievedChunk
from backend.db.pool import get_db_pool
from backend.mcp_server.server import mcp_server


def _parse_sse_frames(raw_body: str) -> list[dict[str, object]]:
    frames: list[dict[str, object]] = []
    for block in raw_body.strip().split("\n\n"):
        if not block.strip():
            continue
        if block.startswith(":"):
            frames.append({"event": "keepalive", "data": {}})
            continue
        event_name = ""
        data_line = ""
        event_id: str | None = None
        for line in block.splitlines():
            if line.startswith("id: "):
                event_id = line[4:].strip()
            elif line.startswith("event: "):
                event_name = line[7:].strip()
            elif line.startswith("data: "):
                data_line = line[6:].strip()
        frames.append(
            {
                "id": event_id,
                "event": event_name,
                "data": json.loads(data_line) if data_line else {},
            }
        )
    return frames


def _mock_pool_for_live_stream(incident_id: object, run_id: object) -> tuple[MagicMock, MagicMock]:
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
            },
            None,  # No existing replayable run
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
    return pool, conn


@pytest.mark.unit
async def test_stream_endpoint_emits_live_sse_events_and_headers() -> None:
    incident_id = uuid4()
    run_id = uuid4()
    pool, conn = _mock_pool_for_live_stream(incident_id, run_id)

    mock_retriever = MagicMock(spec=HybridRetriever)
    mock_retriever.search = AsyncMock(
        return_value=[
            RetrievedChunk(
                id=uuid4(),
                source_path="runbooks/01_db_pool_exhaustion.md",
                title="Runbook: PostgreSQL Connection Pool Exhaustion",
                section="Root Cause",
                chunk_index=1,
                service_tags=["checkout-api"],
                content="Lock:tuple contention exhausts fixed pool_size=20.",
                metadata={},
                rrf_score=2.0 / 61.0,
                vec_rank=1,
                fts_rank=1,
                cosine_similarity=0.90,
                fts_score=0.60,
            )
        ]
    )
    mock_generate = AsyncMock(
        side_effect=[
            SimpleNamespace(
                parsed=MCPToolChoice(
                    action="call_tool",
                    tool_name="check_service_metrics",
                    service="checkout-api",
                    rationale="Verify pool saturation",
                )
            ),
            SimpleNamespace(
                parsed=MCPToolChoice(
                    action="finish",
                    rationale="Pool saturation confirmed",
                )
            ),
            SimpleNamespace(
                parsed=RCAReport(
                    root_cause="PostgreSQL connection pool exhaustion.",
                    confidence=0.92,
                    is_sufficient_evidence=True,
                    evidence_summary=[
                        EvidenceCitation(
                            source_type="runbook",
                            source_ref="Runbook: PostgreSQL Connection Pool Exhaustion",
                            excerpt="Lock:tuple contention exhausts fixed pool_size=20.",
                        ),
                        EvidenceCitation(
                            source_type="mcp_tool",
                            source_ref="check_service_metrics",
                            excerpt="pool_active=20, pool_waiting=47.",
                        ),
                    ],
                    recommended_actions=["Inspect blocking_pid=41892."],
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
            resp = await client.get(f"/api/v1/incidents/{incident_id}/stream")
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers["cache-control"] == "no-cache"
    assert resp.headers["x-accel-buffering"] == "no"

    frames = _parse_sse_frames(resp.text)
    event_names = [f["event"] for f in frames]
    assert event_names == [
        "classified",
        "runbooks_retrieved",
        "mcp_tool_called",
        "rca_generated",
        "done",
    ]
    done_payload = frames[-1]["data"]
    assert isinstance(done_payload, dict)
    assert done_payload["status"] == "completed"
    assert done_payload["replayed"] is False
    assert done_payload["tool_calls_count"] == 1
    assert conn.execute.await_count >= 3


@pytest.mark.unit
async def test_stream_endpoint_replays_completed_run_without_calling_gemini() -> None:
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
            },
            {
                "id": run_id,
                "incident_id": incident_id,
                "fingerprint": "a" * 64,
                "status": "completed",
                "tool_calls_count": 1,
                "retrieval_confidence": 0.91,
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
                        },
                        {
                            "step": "retrieve_runbooks",
                            "status": "completed",
                            "timestamp": now.isoformat(),
                            "detail": "Retrieved runbooks",
                            "metadata": {"retrieval_confidence": 0.91},
                        },
                        {
                            "step": "diagnose_with_mcp",
                            "status": "completed",
                            "timestamp": now.isoformat(),
                            "detail": "Executed MCP tool",
                            "metadata": {
                                "tool_name": "check_service_metrics",
                                "call_index": 1,
                                "latency_ms": 2,
                            },
                        },
                        {
                            "step": "generate_rca",
                            "status": "completed",
                            "timestamp": now.isoformat(),
                            "detail": "Generated RCA",
                            "metadata": {},
                        },
                    ]
                ),
                "fallback_reason": None,
                "started_at": now,
                "completed_at": now,
                "latency_ms": 250,
                "created_at": now,
            },
        ]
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

    # Notice: no get_agent_dependencies override needed because replay never initializes Gemini!
    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[get_db_pool] = lambda: pool

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get(f"/api/v1/incidents/{incident_id}/stream")
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    frames = _parse_sse_frames(resp.text)
    assert [f["event"] for f in frames] == [
        "classified",
        "runbooks_retrieved",
        "mcp_tool_called",
        "rca_generated",
        "done",
    ]
    assert frames[-1]["data"]["replayed"] is True  # type: ignore[index]


@pytest.mark.unit
async def test_stream_returns_404_and_409_before_opening_sse() -> None:
    missing_conn = MagicMock()
    missing_conn.fetchrow = AsyncMock(return_value=None)
    tx_ctx = MagicMock()
    tx_ctx.__aenter__ = AsyncMock(return_value=None)
    tx_ctx.__aexit__ = AsyncMock(return_value=False)
    missing_conn.transaction.return_value = tx_ctx
    acq_ctx = MagicMock()
    acq_ctx.__aenter__ = AsyncMock(return_value=missing_conn)
    acq_ctx.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value = acq_ctx

    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[get_db_pool] = lambda: pool

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            missing_resp = await client.get(f"/api/v1/incidents/{uuid4()}/stream")
            assert missing_resp.status_code == 404

            missing_conn.fetchrow = AsyncMock(
                return_value={
                    "id": uuid4(),
                    "fingerprint": "b" * 64,
                    "title": "Busy",
                    "service": "checkout-api",
                    "environment": "production",
                    "severity": "sev1",
                    "status": "triaging",
                }
            )
            conflict_resp = await client.get(f"/api/v1/incidents/{uuid4()}/stream")
            assert conflict_resp.status_code == 409
    finally:
        app.dependency_overrides.clear()


@pytest.mark.unit
async def test_stream_disconnect_cleans_up_db_lock_and_emits_keepalives() -> None:
    incident_id = uuid4()
    run_id = uuid4()
    pool, conn = _mock_pool_for_live_stream(incident_id, run_id)

    async def slow_search(*_: object, **__: object) -> list[RetrievedChunk]:
        await asyncio.sleep(0.08)
        return []

    mock_retriever = MagicMock(spec=HybridRetriever)
    mock_retriever.search = AsyncMock(side_effect=slow_search)
    deps = AgentDependencies(
        settings=Settings(_env_file=None),
        retriever=mock_retriever,
        mcp_server=mcp_server,
        gemini_client=MagicMock(),
    )

    prep = await prepare_triage_stream(incident_id, pool)
    assert prep.mode == "live"

    gen = stream_incident_triage(prep, pool=pool, deps=deps, keepalive_seconds=0.02)
    seen: list[str] = []
    async for event in gen:
        seen.append(str(event["event"]))
        if event["event"] == "keepalive":
            break
    await gen.aclose()

    assert "classified" in seen
    assert "keepalive" in seen
    # Finalize SQL ran in finally cleanup so incident is released back to 'open'
    finalize_status_args = conn.execute.await_args_list[-1].args
    assert finalize_status_args[2] == "open"


@pytest.mark.unit
async def test_redis_streams_emission_last_event_id_validation_and_partial_resume() -> None:
    from backend.app.api.stream import format_sse_frame, validate_stream_event_id
    from backend.app.services.redis_client import RedisQueueClient, get_redis_client

    # Regex validation allows strict <ms>-<seq> only
    assert validate_stream_event_id("1735300001000-0") == "1735300001000-0"
    assert validate_stream_event_id("  42-7  ") == "42-7"
    assert validate_stream_event_id("invalid-id") is None
    assert validate_stream_event_id("123;DROP") is None
    assert validate_stream_event_id("") is None

    # `: ping` keepalive formatting
    assert format_sse_frame(event="keepalive", data={}) == ": ping\n\n"

    incident_id = uuid4()
    run_id = uuid4()
    pool, _ = _mock_pool_for_live_stream(incident_id, run_id)

    # Real RedisQueueClient unit test with mocked async Redis client storing XADD entries
    stored_entries: list[tuple[str, dict[str, str]]] = []
    seq_counter = 0

    async def fake_xadd(
        _key: str,
        fields: dict[str, str],
        *,
        maxlen: int = 200,  # noqa: ARG001
        approximate: bool = True,  # noqa: ARG001
    ) -> str:
        nonlocal seq_counter
        seq_counter += 1
        entry_id = f"173530000000{seq_counter}-0"
        stored_entries.append((entry_id, dict(fields)))
        return entry_id

    async def fake_xrange(
        _key: str,
        *,
        min: str = "-",
        max: str = "+",  # noqa: A002, ARG001
        count: int = 100,
    ) -> list[tuple[str, dict[str, str]]]:
        if min == "-":
            return stored_entries[:count]
        target = min.lstrip("(")
        after = False
        result: list[tuple[str, dict[str, str]]] = []
        for entry_id, fields in stored_entries:
            if after:
                result.append((entry_id, fields))
            elif entry_id == target:
                after = True
        return result[:count]

    mock_redis_raw = MagicMock()
    mock_redis_raw.xadd = AsyncMock(side_effect=fake_xadd)
    mock_redis_raw.expire = AsyncMock(return_value=True)
    mock_redis_raw.xrange = AsyncMock(side_effect=fake_xrange)
    redis_client = RedisQueueClient(client=mock_redis_raw, key_prefix="triage")

    mock_retriever = MagicMock(spec=HybridRetriever)
    mock_retriever.search = AsyncMock(
        return_value=[
            RetrievedChunk(
                id=uuid4(),
                source_path="runbooks/01_db_pool_exhaustion.md",
                title="Runbook: PostgreSQL Connection Pool Exhaustion",
                section="Root Cause",
                chunk_index=1,
                service_tags=["checkout-api"],
                content="Lock:tuple contention exhausts fixed pool_size=20.",
                metadata={},
                rrf_score=2.0 / 61.0,
                vec_rank=1,
                fts_rank=1,
                cosine_similarity=0.90,
                fts_score=0.60,
            )
        ]
    )
    mock_generate = AsyncMock(
        side_effect=[
            SimpleNamespace(
                parsed=MCPToolChoice(
                    action="call_tool",
                    tool_name="check_service_metrics",
                    service="checkout-api",
                    rationale="Verify pool saturation",
                )
            ),
            SimpleNamespace(
                parsed=MCPToolChoice(action="finish", rationale="Pool saturation confirmed")
            ),
            SimpleNamespace(
                parsed=RCAReport(
                    root_cause="PostgreSQL connection pool exhaustion.",
                    confidence=0.92,
                    is_sufficient_evidence=True,
                    evidence_summary=[
                        EvidenceCitation(
                            source_type="runbook",
                            source_ref="Runbook: PostgreSQL Connection Pool Exhaustion",
                            excerpt="Lock:tuple contention exhausts fixed pool_size=20.",
                        )
                    ],
                    recommended_actions=["Inspect blocking_pid=41892."],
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
    app.dependency_overrides[get_redis_client] = lambda: redis_client
    app.dependency_overrides[get_agent_dependencies] = lambda: deps

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            live_resp = await client.get(f"/api/v1/incidents/{incident_id}/stream")
            assert live_resp.status_code == 200
            live_frames = _parse_sse_frames(live_resp.text)
            assert [f["event"] for f in live_frames] == [
                "classified",
                "runbooks_retrieved",
                "mcp_tool_called",
                "rca_generated",
                "done",
            ]
            assert live_frames[0]["id"] == "1735300000001-0"
            assert live_frames[1]["id"] == "1735300000002-0"
            # Verify XADD + EXPIRE(3600) populated Redis Stream
            assert len(stored_entries) == 5
            mock_redis_raw.expire.assert_awaited_with(f"triage:stream:{incident_id}", 3600)

            # Reconnect after runbooks_retrieved (id=1735300000002-0): only 3 missed events emitted
            resume_resp = await client.get(
                f"/api/v1/incidents/{incident_id}/stream",
                headers={"Last-Event-ID": "1735300000002-0"},
            )
            assert resume_resp.status_code == 200
            resumed_frames = _parse_sse_frames(resume_resp.text)
            assert [f["event"] for f in resumed_frames] == [
                "mcp_tool_called",
                "rca_generated",
                "done",
            ]
            assert resumed_frames[0]["id"] == "1735300000003-0"
            # LLM was NEVER re-invoked on Redis Streams resume
            assert mock_generate.await_count == 3

            # Expired/absent Redis stream falls back to Postgres triage_runs replay
            stored_entries.clear()
            now = datetime(2026, 12, 27, 12, 0, 0, tzinfo=UTC)
            conn = pool.acquire.return_value.__aenter__.return_value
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
                    },
                    {
                        "id": run_id,
                        "incident_id": incident_id,
                        "fingerprint": "a" * 64,
                        "status": "completed",
                        "tool_calls_count": 1,
                        "retrieval_confidence": 0.90,
                        "root_cause": "DB pool exhaustion",
                        "evidence_summary": json.dumps([]),
                        "recommended_actions": json.dumps(["Kill blocking pid"]),
                        "timeline_events": json.dumps(
                            [
                                {
                                    "step": "classify_incident",
                                    "status": "completed",
                                    "timestamp": now.isoformat(),
                                    "detail": "Classified",
                                    "metadata": {},
                                }
                            ]
                        ),
                        "fallback_reason": None,
                        "started_at": now,
                        "completed_at": now,
                        "latency_ms": 200,
                        "created_at": now,
                    },
                ]
            )
            pg_fallback_resp = await client.get(
                f"/api/v1/incidents/{incident_id}/stream?last_event_id=1735300000002-0"
            )
            assert pg_fallback_resp.status_code == 200
            pg_frames = _parse_sse_frames(pg_fallback_resp.text)
            assert [f["event"] for f in pg_frames] == ["classified", "done"]
            assert pg_frames[-1]["data"]["replayed"] is True  # type: ignore[index]
    finally:
        app.dependency_overrides.clear()
