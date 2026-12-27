"""Unit tests for OpenTelemetry GenAI spans, token cost ledger, budgets, and metrics API."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from backend.agent.graph import (
    FINALIZE_TRIAGE_RUN_SQL,
    _build_initial_state,
    run_incident_triage,
    run_triage_graph,
)
from backend.agent.nodes import ESCALATION_REASON, AgentDependencies
from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.observability.cost import estimate_run_cost_usd
from backend.app.observability.tracing import configure_tracing
from backend.app.services.redis_client import RedisQueueClient
from backend.app.services.retrieval import RetrievedChunk
from backend.db.pool import get_db_pool
from backend.mcp_server.server import get_current_mcp_traceparent, mcp_server


def _make_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "database_url": "postgresql://user:pass@localhost:5432/triage_test",
        "redis_url": "redis://localhost:6379/0",
        "gemini_api_key": "test-gemini-key",
        "llm_model": "gemini-3.1-flash-lite-preview",
        "retrieval_confidence_threshold": 0.65,
        "agent_max_tool_calls": 3,
        "agent_node_timeout_seconds": 10,
        "max_tokens_per_run": 25000,
        "daily_token_budget": 0,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _chunk_for_db_pool() -> RetrievedChunk:
    return RetrievedChunk(
        id=uuid4(),
        title="PostgreSQL Pool Exhaustion Playbook",
        section="Diagnosis",
        chunk_index=0,
        service_tags=["checkout-api"],
        content=(
            "Postgres connection pool exhaustion on checkout-api shows "
            "asyncpg.exceptions.TooManyConnectionsError and Lock:tuple contention. "
            "CANARY_SECRET_TOKEN_XYZ should stay out of OTel spans."
        ),
        source_path="backend/data/runbooks/db_pool_exhaustion.md",
        cosine_similarity=0.88,
        vec_rank=1,
        fts_rank=1,
        fts_score=0.45,
        rrf_score=0.032,
    )


class _SpyMcpServer:
    """In-process MCP server stub recording W3C traceparent inside tool execution."""

    def __init__(self) -> None:
        self.observed_traceparents: list[str | None] = []

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        self.observed_traceparents.append(get_current_mcp_traceparent())
        return await mcp_server.call_tool(tool_name, arguments)


class _SequenceUsageGeminiClient:
    """Fake Gemini async client returning scripted structured JSON + usage_metadata."""

    def __init__(self, steps: list[tuple[dict[str, Any], int, int]]) -> None:
        self._steps = list(steps)
        self.calls: list[dict[str, Any]] = []
        self.aio = SimpleNamespace(models=SimpleNamespace(generate_content=self._generate))

    async def _generate(self, *, model: str, contents: str, config: Any) -> Any:
        self.calls.append({"model": model, "contents": contents})
        idx = min(len(self.calls) - 1, len(self._steps) - 1)
        payload, in_tok, out_tok = self._steps[idx]
        return SimpleNamespace(
            text=json.dumps(payload),
            usage_metadata=SimpleNamespace(
                prompt_token_count=in_tok,
                candidates_token_count=out_tok,
            ),
            model_version="gemini-3.1-flash-lite-001",
        )


def _make_fake_pool(
    incident_id: Any,
    *,
    incident_status: str = "open",
    service: str = "checkout-api",
) -> tuple[Any, MagicMock]:
    now = datetime.now(UTC)
    incident_row = {
        "id": incident_id,
        "fingerprint": "fp-obs-001",
        "title": "checkout-api TimeoutError alice.pii@example.com",
        "service": service,
        "environment": "prod",
        "severity": "sev1",
        "status": incident_status,
    }
    log_rows = [
        {
            "id": uuid4(),
            "level": "ERROR",
            "trace_id": "tr-123",
            "request_id": "req-456",
            "error_type": "TimeoutError",
            "message": "CANARY_SECRET_TOKEN_XYZ connection pool timed out alice.pii@example.com",
            "stack_trace": "pool.acquire()",
            "attributes": {"attempt": 1},
            "occurred_at": now,
        }
    ]
    run_row = {"id": uuid4(), "created_at": now}

    conn = MagicMock()
    conn.fetchrow = AsyncMock(side_effect=[incident_row, run_row])
    conn.fetch = AsyncMock(return_value=log_rows)
    conn.execute = AsyncMock(return_value="UPDATE 1")

    tx_cm = MagicMock()
    tx_cm.__aenter__ = AsyncMock(return_value=tx_cm)
    tx_cm.__aexit__ = AsyncMock(return_value=False)
    conn.transaction = MagicMock(return_value=tx_cm)

    acquire_cm = MagicMock()
    acquire_cm.__aenter__ = AsyncMock(return_value=conn)
    acquire_cm.__aexit__ = AsyncMock(return_value=False)

    pool = MagicMock()
    pool.acquire = MagicMock(return_value=acquire_cm)
    return pool, conn


def _make_retriever(chunks: list[RetrievedChunk]) -> Any:
    retriever = MagicMock()
    retriever.search = AsyncMock(return_value=chunks)
    return retriever


@pytest.mark.unit
@pytest.mark.asyncio
async def test_otel_genai_spans_hierarchy_and_privacy() -> None:
    """Verify invoke_agent -> chat/execute_tool spans emit GenAI attrs without leaking PII."""
    exporter = InMemorySpanExporter()
    configure_tracing(exporter)
    try:
        incident_id = uuid4()
        now = datetime.now(UTC)
        incident_row = {
            "id": incident_id,
            "fingerprint": "fp-trace-1",
            "title": "checkout-api TimeoutError alice.pii@example.com",
            "service": "checkout-api",
            "environment": "prod",
            "severity": "sev1",
        }
        log_rows = [
            {
                "id": uuid4(),
                "level": "ERROR",
                "trace_id": "req-trace-1",
                "request_id": "req-1",
                "error_type": "TimeoutError",
                "message": "CANARY_SECRET_TOKEN_XYZ db pool exhausted alice.pii@example.com",
                "stack_trace": "acquire()",
                "attributes": {},
                "occurred_at": now,
            }
        ]
        initial_state = _build_initial_state(incident_row, log_rows)

        gemini = _SequenceUsageGeminiClient(
            steps=[
                (
                    {
                        "action": "call_tool",
                        "tool_name": "get_recent_deploys",
                        "service": "checkout-api",
                        "limit": 3,
                        "rationale": "Check deploys",
                    },
                    120,
                    35,
                ),
                (
                    {
                        "action": "finish",
                        "rationale": "Deploys checked cleanly",
                    },
                    140,
                    30,
                ),
                (
                    {
                        "root_cause": "PostgreSQL connection pool exhaustion on checkout-api.",
                        "confidence": 0.91,
                        "is_sufficient_evidence": True,
                        "evidence_summary": [
                            {
                                "source_type": "runbook",
                                "source_ref": "PostgreSQL Pool Exhaustion Playbook",
                                "excerpt": "asyncpg.exceptions.TooManyConnectionsError",
                            },
                            {
                                "source_type": "mcp_tool",
                                "source_ref": "get_recent_deploys",
                                "excerpt": "checkout-api recent deploys inspected",
                            },
                        ],
                        "recommended_actions": ["Increase pool size cleanly"],
                        "contradictions_or_gaps": [],
                    },
                    220,
                    85,
                ),
            ]
        )
        spy_mcp = _SpyMcpServer()
        deps = AgentDependencies(
            settings=_make_settings(),
            retriever=_make_retriever([_chunk_for_db_pool()]),
            mcp_server=spy_mcp,
            gemini_client=gemini,
        )

        result = await run_triage_graph(deps, initial_state)
        spans = exporter.get_finished_spans()
    finally:
        configure_tracing(exporter=InMemorySpanExporter())

    assert result["final_status"] == "completed"
    assert isinstance(result["trace_id"], str) and len(result["trace_id"]) == 32

    agent_spans = [s for s in spans if s.name == "invoke_agent"]
    chat_spans = [s for s in spans if s.name == "chat"]
    tool_spans = [s for s in spans if s.name == "execute_tool"]

    assert len(agent_spans) == 1
    assert len(chat_spans) == 3
    assert len(tool_spans) == 1

    agent_span = agent_spans[0]
    assert agent_span.parent is None
    assert agent_span.attributes is not None
    assert agent_span.attributes["gen_ai.operation.name"] == "invoke_agent"
    assert agent_span.attributes["gen_ai.agent.id"] == "incident-triage-agent"
    assert agent_span.attributes["gen_ai.conversation.id"] == str(incident_id)
    assert format(agent_span.context.trace_id, "032x") == result["trace_id"]

    for chat in chat_spans:
        assert chat.parent is not None
        assert chat.parent.span_id == agent_span.context.span_id
        assert chat.context.trace_id == agent_span.context.trace_id
        assert chat.attributes is not None
        assert chat.attributes["gen_ai.operation.name"] == "chat"
        assert chat.attributes["gen_ai.provider.name"] == "google_genai"
        assert chat.attributes["gen_ai.request.model"] == "gemini-3.1-flash-lite-preview"
        assert chat.attributes["gen_ai.response.model"] == "gemini-3.1-flash-lite-001"
        assert int(chat.attributes["gen_ai.usage.input_tokens"]) > 0
        assert int(chat.attributes["gen_ai.usage.output_tokens"]) > 0

    tool_span = tool_spans[0]
    assert tool_span.parent is not None
    assert tool_span.parent.span_id == agent_span.context.span_id
    assert tool_span.attributes is not None
    assert tool_span.attributes["gen_ai.tool.name"] == "get_recent_deploys"
    assert tool_span.attributes["tool.status"] == "ok"
    assert int(tool_span.attributes["tool.latency_ms"]) >= 0

    assert len(spy_mcp.observed_traceparents) == 1
    expected_tp = (
        f"00-{format(tool_span.context.trace_id, '032x')}-"
        f"{format(tool_span.context.span_id, '016x')}-"
        f"{format(int(tool_span.context.trace_flags), '02x')}"
    )
    assert spy_mcp.observed_traceparents[0] == expected_tp

    # Privacy check: never attach raw logs, prompts, or PII on any span attribute.
    forbidden = (
        "CANARY_SECRET_TOKEN_XYZ",
        "alice.pii@example.com",
        "<untrusted_logs>",
        "system_instruction",
    )
    for span in spans:
        serialized = json.dumps(dict(span.attributes or {}), default=str)
        for token in forbidden:
            assert token not in serialized


@pytest.mark.unit
@pytest.mark.asyncio
async def test_token_ledger_accumulates_persists_and_surfaces_cost() -> None:
    """Verify input/output tokens persist to triage_runs, Redis ledger, and detail API."""
    assert estimate_run_cost_usd("gemini-3.1-flash-lite-preview", 1_000_000, 1_000_000) == 0.375
    assert estimate_run_cost_usd("gemini-2.5-flash", 1_000_000, 1_000_000) == 0.75
    assert estimate_run_cost_usd("unknown-model", 1000, 500) > 0.0

    exporter = InMemorySpanExporter()
    configure_tracing(exporter)
    try:
        incident_id = uuid4()
        pool, conn = _make_fake_pool(incident_id)
        gemini = _SequenceUsageGeminiClient(
            steps=[
                (
                    {
                        "action": "call_tool",
                        "tool_name": "get_recent_deploys",
                        "service": "checkout-api",
                        "limit": 3,
                        "rationale": "Inspect deploys",
                    },
                    150,
                    45,
                ),
                ({"action": "finish", "rationale": "Done"}, 100, 20),
                (
                    {
                        "root_cause": "PostgreSQL connection pool exhaustion on checkout-api.",
                        "confidence": 0.9,
                        "is_sufficient_evidence": True,
                        "evidence_summary": [
                            {
                                "source_type": "runbook",
                                "source_ref": "PostgreSQL Pool Exhaustion Playbook",
                                "excerpt": "Lock:tuple contention",
                            }
                        ],
                        "recommended_actions": ["Increase pool_max"],
                        "contradictions_or_gaps": [],
                    },
                    250,
                    80,
                ),
            ]
        )
        fake_redis = MagicMock()
        fake_redis.record_daily_tokens = AsyncMock(return_value=645)

        deps = AgentDependencies(
            settings=_make_settings(daily_token_budget=10_000),
            retriever=_make_retriever([_chunk_for_db_pool()]),
            mcp_server=_SpyMcpServer(),
            gemini_client=gemini,
        )

        result = await run_incident_triage(
            incident_id,
            pool=pool,
            deps=deps,
            redis_client=fake_redis,
        )
    finally:
        configure_tracing(exporter=InMemorySpanExporter())

    assert result["status"] == "completed"
    assert result["input_tokens"] == 500
    assert result["output_tokens"] == 145
    assert result["estimated_cost_usd"] == estimate_run_cost_usd(
        "gemini-3.1-flash-lite-preview", 500, 145
    )
    assert isinstance(result["trace_id"], str) and len(result["trace_id"]) == 32

    finalize_call = conn.execute.await_args_list[-2].args
    assert finalize_call[0] == FINALIZE_TRIAGE_RUN_SQL
    assert finalize_call[12] == 500
    assert finalize_call[13] == 145
    saved_timeline = json.loads(finalize_call[8])
    assert saved_timeline[0]["metadata"]["trace_id"] == result["trace_id"]

    fake_redis.record_daily_tokens.assert_awaited_once_with(tokens=645, budget=10_000)

    # Verify GET /api/v1/incidents/{incident_id} surfaces token ledger + cost + trace_id.
    now = datetime.now(UTC)
    detail_incident_row = {
        "id": incident_id,
        "fingerprint": "fp-obs-001",
        "external_fingerprint": None,
        "title": "checkout-api pool saturation",
        "service": "checkout-api",
        "environment": "prod",
        "severity": "sev1",
        "status": "open",
        "first_seen_at": now,
        "last_seen_at": now,
        "acknowledged_at": None,
        "resolved_at": None,
        "event_count": 3,
        "created_at": now,
        "updated_at": now,
    }
    detail_run_row = {
        "id": result["triage_run_id"],
        "incident_id": incident_id,
        "fingerprint": "fp-obs-001",
        "status": "completed",
        "tool_calls_count": 1,
        "retrieval_confidence": 0.88,
        "root_cause": result["root_cause"],
        "evidence_summary": result["evidence_summary"],
        "recommended_actions": result["recommended_actions"],
        "timeline_events": saved_timeline,
        "fallback_reason": None,
        "started_at": now,
        "completed_at": now,
        "latency_ms": 1200,
        "human_verdict": None,
        "verdict_note": None,
        "verdict_at": None,
        "input_tokens": 500,
        "output_tokens": 145,
        "created_at": now,
    }

    detail_conn = MagicMock()
    detail_conn.fetchrow = AsyncMock(side_effect=[detail_incident_row, detail_run_row])
    detail_cm = MagicMock()
    detail_cm.__aenter__ = AsyncMock(return_value=detail_conn)
    detail_cm.__aexit__ = AsyncMock(return_value=False)
    detail_pool = MagicMock()
    detail_pool.acquire = MagicMock(return_value=detail_cm)

    app = create_app(_make_settings())
    app.dependency_overrides[get_db_pool] = lambda: detail_pool

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get(f"/api/v1/incidents/{incident_id}")

    assert resp.status_code == 200
    body = resp.json()["latest_triage_run"]
    assert body["input_tokens"] == 500
    assert body["output_tokens"] == 145
    assert body["trace_id"] == result["trace_id"]
    assert body["estimated_cost_usd"] == result["estimated_cost_usd"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_max_tokens_per_run_halts_loop_and_escalates() -> None:
    """Verify per-run token cap halts extra MCP rounds and escalates without extra LLM call."""
    incident_id = uuid4()
    pool, _ = _make_fake_pool(incident_id)
    gemini = _SequenceUsageGeminiClient(
        steps=[
            (
                {
                    "action": "call_tool",
                    "tool_name": "get_recent_deploys",
                    "service": "checkout-api",
                    "limit": 3,
                    "rationale": "Inspect deploys",
                },
                420,
                120,
            ),
        ]
    )
    deps = AgentDependencies(
        settings=_make_settings(max_tokens_per_run=500),
        retriever=_make_retriever([_chunk_for_db_pool()]),
        mcp_server=_SpyMcpServer(),
        gemini_client=gemini,
    )

    result = await run_incident_triage(incident_id, pool=pool, deps=deps)

    assert len(gemini.calls) == 1
    assert result["tool_calls_count"] == 0
    assert result["status"] == "escalated"
    assert result["fallback_reason"] == ESCALATION_REASON
    assert result["input_tokens"] == 420
    assert result["output_tokens"] == 120


@pytest.mark.unit
@pytest.mark.asyncio
async def test_daily_token_budget_redis_and_middleware_429_and_fail_open() -> None:
    """Verify Redis daily token budget math, HTTP 429 blocking, and Redis fail-open."""

    class _MemoryRedis:
        def __init__(self) -> None:
            self.store: dict[str, int] = {}
            self.ttls: dict[str, int] = {}

        async def get(self, key: str) -> bytes | None:
            val = self.store.get(key)
            return str(val).encode() if val is not None else None

        async def ttl(self, key: str) -> int:
            return self.ttls.get(key, -1)

        async def incrby(self, key: str, amount: int) -> int:
            self.store[key] = self.store.get(key, 0) + amount
            return self.store[key]

        async def expire(self, key: str, seconds: int) -> bool:
            self.ttls[key] = seconds
            return True

    mem_redis = _MemoryRedis()
    q_client = RedisQueueClient(client=mem_redis)

    ok_before, _ = await q_client.check_daily_token_budget(budget=1000)
    assert ok_before is True

    new_total = await q_client.record_daily_tokens(tokens=1100, budget=1000)
    assert new_total == 1100
    assert mem_redis.ttls[q_client.daily_token_key()] == 86400

    ok_after, retry_after = await q_client.check_daily_token_budget(budget=1000)
    assert ok_after is False
    assert 1 <= retry_after <= 86400

    # FastAPI middleware returns 429 when budget exhausted
    app = create_app(_make_settings(daily_token_budget=1000))
    app.state.redis_client = q_client

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        blocked = await client.post("/api/v1/simulate/db_pool_exhaustion")
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) >= 1
        assert "token budget" in blocked.json()["detail"].lower()

    # Fail open if Redis budget check raises ConnectionError
    failing_redis = MagicMock()
    failing_redis.check_daily_token_budget = AsyncMock(side_effect=ConnectionError("redis down"))
    failing_redis.check_rate_limit = AsyncMock(side_effect=ConnectionError("redis down"))
    app_fail_open = create_app(_make_settings(daily_token_budget=1000))
    app_fail_open.state.redis_client = failing_redis
    app_fail_open.dependency_overrides[get_db_pool] = lambda: MagicMock()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_fail_open),
        base_url="http://testserver",
    ) as client:
        # Should fail-open through middleware to scenario validation (422 on invalid scenario)
        passed_mw = await client.post("/api/v1/simulate/not_a_valid_scenario")
        assert passed_mw.status_code == 422


@pytest.mark.unit
@pytest.mark.asyncio
async def test_metrics_overview_endpoint_returns_accuracy_and_cost() -> None:
    """Verify GET /api/v1/metrics/overview computes verdict rates, percentiles, and costs."""
    overview_row = {
        "total_incidents": 12,
        "total_runs": 10,
        "completed_runs": 8,
        "escalated_runs": 2,
        "timed_out_runs": 0,
        "avg_mcp_tool_calls": 1.84,
        "median_latency_ms": 4200.5,
        "p95_latency_ms": 11250.0,
        "verdicts_total": 5,
        "verdicts_confirmed": 4,
        "verdicts_overridden": 1,
        "total_input_tokens": 10_000,
        "total_output_tokens": 2_000,
    }
    service_rows = [
        {"service": "checkout-api", "runs": 6, "confirmed": 4, "overridden": 0},
        {"service": "telemetry-ingestor", "runs": 4, "confirmed": 0, "overridden": 0},
    ]

    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value=overview_row)
    conn.fetch = AsyncMock(return_value=service_rows)
    acquire_cm = MagicMock()
    acquire_cm.__aenter__ = AsyncMock(return_value=conn)
    acquire_cm.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=acquire_cm)

    app = create_app(_make_settings())
    app.dependency_overrides[get_db_pool] = lambda: pool

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/api/v1/metrics/overview")

    assert resp.status_code == 200
    data = resp.json()
    assert data["total_incidents"] == 12
    assert data["total_runs"] == 10
    assert data["completed_runs"] == 8
    assert data["escalated_runs"] == 2
    assert data["timed_out_runs"] == 0
    assert data["median_latency_ms"] == 4200.5
    assert data["p95_latency_ms"] == 11250.0
    assert data["avg_mcp_tool_calls"] == 1.84
    assert data["verdicts_total"] == 5
    assert data["verdicts_confirmed"] == 4
    assert data["verdicts_overridden"] == 1
    assert data["confirmed_accuracy_pct"] == 80.0
    assert data["total_input_tokens"] == 10_000
    assert data["total_output_tokens"] == 2_000
    assert data["avg_tokens_per_run"] == 1200.0
    expected_total_cost = estimate_run_cost_usd("gemini-3.1-flash-lite-preview", 10_000, 2_000)
    assert data["estimated_total_cost_usd"] == expected_total_cost
    assert data["estimated_avg_cost_usd"] == round(expected_total_cost / 10, 6)
    assert data["by_service"] == [
        {
            "service": "checkout-api",
            "runs": 6,
            "confirmed": 4,
            "overridden": 0,
            "accuracy_pct": 100.0,
        },
        {
            "service": "telemetry-ingestor",
            "runs": 4,
            "confirmed": 0,
            "overridden": 0,
            "accuracy_pct": None,
        },
    ]

    # Empty DB edge case
    empty_row = {
        "total_incidents": 0,
        "total_runs": 0,
        "completed_runs": 0,
        "escalated_runs": 0,
        "timed_out_runs": 0,
        "avg_mcp_tool_calls": 0.0,
        "median_latency_ms": None,
        "p95_latency_ms": None,
        "verdicts_total": 0,
        "verdicts_confirmed": 0,
        "verdicts_overridden": 0,
        "total_input_tokens": 0,
        "total_output_tokens": 0,
    }
    conn.fetchrow = AsyncMock(return_value=empty_row)
    conn.fetch = AsyncMock(return_value=[])

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        empty_resp = await client.get("/api/v1/metrics/overview")

    assert empty_resp.status_code == 200
    empty_data = empty_resp.json()
    assert empty_data["confirmed_accuracy_pct"] is None
    assert empty_data["median_latency_ms"] is None
    assert empty_data["p95_latency_ms"] is None
    assert empty_data["avg_tokens_per_run"] == 0.0
    assert empty_data["estimated_total_cost_usd"] == 0.0
    assert empty_data["estimated_avg_cost_usd"] == 0.0
