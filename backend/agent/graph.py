"""Compiled LangGraph state machine, live SSE streamer, and PostgreSQL persistence."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

import asyncpg
from langgraph.graph import END, START, StateGraph

from backend.agent.nodes import (
    ESCALATION_REASON,
    AgentDependencies,
    classify_incident_node,
    diagnose_with_mcp_node,
    escalate_fallback_node,
    generate_rca_node,
    retrieve_runbooks_node,
)
from backend.agent.state import TriageRunStatus, TriageState
from backend.app.observability.cost import estimate_run_cost_usd
from backend.app.observability.tracing import start_invoke_agent_span
from backend.app.services.redis_client import RedisQueueClient

logger = logging.getLogger(__name__)

SELECT_INCIDENT_FOR_UPDATE_SQL = """
SELECT id, fingerprint, title, service, environment, severity, status
FROM incidents
WHERE id = $1
FOR UPDATE;
"""

SELECT_LATEST_TRIAGE_RUN_FOR_STREAM_SQL = """
SELECT
    id,
    incident_id,
    fingerprint,
    status,
    tool_calls_count,
    retrieval_confidence,
    root_cause,
    evidence_summary,
    recommended_actions,
    timeline_events,
    fallback_reason,
    input_tokens,
    output_tokens,
    started_at,
    completed_at,
    latency_ms,
    created_at
FROM triage_runs
WHERE incident_id = $1
ORDER BY created_at DESC, id DESC
LIMIT 1;
"""

SELECT_INCIDENT_LOGS_SQL = """
SELECT
    id,
    level,
    trace_id,
    request_id,
    error_type,
    LEFT(message, 1024) AS message,
    LEFT(stack_trace, 2048) AS stack_trace,
    attributes,
    occurred_at
FROM log_events
WHERE incident_id = $1
ORDER BY occurred_at DESC
LIMIT 15;
"""

INSERT_TRIAGE_RUN_SQL = """
INSERT INTO triage_runs (
    incident_id,
    fingerprint,
    status,
    tool_calls_count,
    started_at
)
VALUES ($1, $2, 'running', 0, $3)
RETURNING id, created_at;
"""

MARK_INCIDENT_TRIAGING_SQL = """
UPDATE incidents
SET status = 'triaging', updated_at = NOW()
WHERE id = $1;
"""

FINALIZE_TRIAGE_RUN_SQL = """
UPDATE triage_runs
SET
    status = $2,
    tool_calls_count = $3,
    retrieval_confidence = $4,
    root_cause = $5,
    evidence_summary = $6::jsonb,
    recommended_actions = $7::jsonb,
    timeline_events = $8::jsonb,
    fallback_reason = $9,
    completed_at = $10,
    latency_ms = $11,
    input_tokens = $12,
    output_tokens = $13
WHERE id = $1;
"""

FINALIZE_INCIDENT_STATUS_SQL = """
UPDATE incidents
SET status = $2, updated_at = NOW()
WHERE id = $1 AND status = 'triaging';
"""


class IncidentNotFoundError(LookupError):
    """Raised when triage is requested for a non-existent incident ID."""


class IncidentConflictError(RuntimeError):
    """Raised when an incident cannot be claimed for triage due to state conflict."""


@dataclass(frozen=True)
class StreamPreparation:
    """Short-lived DB claim or replay descriptor prepared before opening SSE."""

    mode: Literal["replay", "live"]
    incident_id: UUID
    fingerprint: str
    replay_run: dict[str, Any] | None = None
    triage_run_id: UUID | None = None
    run_created_at: datetime | None = None
    started_at: datetime | None = None
    initial_state: TriageState | None = None


def build_triage_graph(deps: AgentDependencies) -> Any:
    """Build and compile the bounded stateful LangGraph triage workflow."""
    max_calls = min(3, max(1, deps.settings.agent_max_tool_calls))

    async def _retrieve_node(state: TriageState) -> dict[str, Any]:
        return await retrieve_runbooks_node(state, deps)

    async def _diagnose_node(state: TriageState) -> dict[str, Any]:
        return await diagnose_with_mcp_node(state, deps)

    async def _rca_node(state: TriageState) -> dict[str, Any]:
        return await generate_rca_node(state, deps)

    def route_after_retrieval(state: TriageState) -> str:
        if state.get("final_status") == "timed_out":
            return END
        chunks = state.get("retrieved_chunks", [])
        confidence = state.get("retrieval_confidence", 0.0)
        if not chunks or confidence < deps.settings.retrieval_confidence_threshold:
            return "escalate_fallback"
        return "diagnose_with_mcp"

    def route_after_diagnose(state: TriageState) -> str:
        if state.get("final_status") == "timed_out":
            return END
        total_tokens = int(state.get("input_tokens", 0) or 0) + int(
            state.get("output_tokens", 0) or 0
        )
        if state.get("budget_exceeded") or total_tokens >= deps.settings.max_tokens_per_run:
            return "escalate_fallback"
        if state.get("diagnosis_complete") or state.get("tool_calls_count", 0) >= max_calls:
            return "generate_rca"
        return "diagnose_with_mcp"

    def route_after_rca(state: TriageState) -> str:
        if state.get("final_status") == "timed_out":
            return END
        if state.get("rca_report") is None:
            return "escalate_fallback"
        return END

    graph = StateGraph(TriageState)
    graph.add_node("classify_incident", classify_incident_node)
    graph.add_node("retrieve_runbooks", _retrieve_node)
    graph.add_node("diagnose_with_mcp", _diagnose_node)
    graph.add_node("generate_rca", _rca_node)
    graph.add_node("escalate_fallback", escalate_fallback_node)

    graph.add_edge(START, "classify_incident")
    graph.add_edge("classify_incident", "retrieve_runbooks")
    graph.add_conditional_edges(
        "retrieve_runbooks",
        route_after_retrieval,
        {
            "diagnose_with_mcp": "diagnose_with_mcp",
            "escalate_fallback": "escalate_fallback",
            END: END,
        },
    )
    graph.add_conditional_edges(
        "diagnose_with_mcp",
        route_after_diagnose,
        {
            "diagnose_with_mcp": "diagnose_with_mcp",
            "generate_rca": "generate_rca",
            "escalate_fallback": "escalate_fallback",
            END: END,
        },
    )
    graph.add_conditional_edges(
        "generate_rca",
        route_after_rca,
        {
            "escalate_fallback": "escalate_fallback",
            END: END,
        },
    )
    graph.add_edge("escalate_fallback", END)

    return graph.compile()


def _decode_json_field(raw: Any) -> dict[str, Any]:
    """Safely decode JSONB column into a dictionary."""
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    return dict(raw)


def _decode_json_list(raw: Any) -> list[Any]:
    """Safely decode JSONB array column into a list."""
    if raw is None:
        return []
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    return list(raw)


def _derive_incident_status(run_status: TriageRunStatus) -> str:
    """Map triage run status to incidents.status while preserving active dedup unless escalated."""
    if run_status == "escalated":
        return "escalated"
    return "open"


def _build_initial_state(
    incident_row: Any,
    log_rows: list[Any],
) -> TriageState:
    """Build initial TriageState from claimed incident and bounded log rows."""
    sample_logs = [
        {
            "id": str(row["id"]),
            "level": row["level"],
            "trace_id": row["trace_id"],
            "request_id": row["request_id"],
            "error_type": row["error_type"],
            "message": row["message"],
            "stack_trace": row["stack_trace"],
            "attributes": _decode_json_field(row["attributes"]),
            "occurred_at": (
                row["occurred_at"].isoformat()
                if hasattr(row["occurred_at"], "isoformat")
                else str(row["occurred_at"])
            ),
        }
        for row in log_rows
    ]
    return {
        "incident_id": str(incident_row["id"]),
        "fingerprint": incident_row["fingerprint"],
        "service": incident_row["service"],
        "environment": incident_row["environment"],
        "severity": incident_row["severity"],
        "title": incident_row["title"],
        "sample_logs": sample_logs,
        "symptom_summary": "",
        "query_text": "",
        "retrieved_chunks": [],
        "retrieval_confidence": 0.0,
        "tool_calls_count": 0,
        "tool_history": [],
        "diagnosis_complete": False,
        "rca_report": None,
        "final_status": "running",
        "fallback_reason": None,
        "timeline_events": [],
        "error_detail": None,
        "trace_id": None,
        "input_tokens": 0,
        "output_tokens": 0,
        "budget_exceeded": False,
    }


async def _claim_incident_transaction(
    incident_id: UUID,
    pool: asyncpg.Pool,
    *,
    allow_replay: bool,
) -> StreamPreparation:
    """Claim incident with a short FOR UPDATE lock or return an already-terminal run for replay."""
    started_at = datetime.now(UTC)

    async with pool.acquire(timeout=5.0) as conn, conn.transaction():
        incident_row = await conn.fetchrow(SELECT_INCIDENT_FOR_UPDATE_SQL, incident_id)
        if incident_row is None:
            raise IncidentNotFoundError(f"Incident {incident_id} not found")

        current_status = incident_row["status"]
        if current_status == "triaging":
            msg = f"Incident {incident_id} is already undergoing triage."
            raise IncidentConflictError(msg)

        if allow_replay:
            latest_run = await conn.fetchrow(
                SELECT_LATEST_TRIAGE_RUN_FOR_STREAM_SQL,
                incident_id,
            )
            if latest_run is not None and latest_run["status"] in ("completed", "escalated"):
                return StreamPreparation(
                    mode="replay",
                    incident_id=incident_id,
                    fingerprint=incident_row["fingerprint"],
                    replay_run=dict(latest_run),
                )

        if current_status == "resolved":
            msg = f"Resolved incident {incident_id} cannot be re-triaged."
            raise IncidentConflictError(msg)

        try:
            await conn.execute(MARK_INCIDENT_TRIAGING_SQL, incident_id)
        except asyncpg.UniqueViolationError as exc:
            msg = f"Another active incident already owns fingerprint for {incident_id}."
            raise IncidentConflictError(msg) from exc

        log_rows = await conn.fetch(SELECT_INCIDENT_LOGS_SQL, incident_id)
        run_row = await conn.fetchrow(
            INSERT_TRIAGE_RUN_SQL,
            incident_id,
            incident_row["fingerprint"],
            started_at,
        )

    if run_row is None:
        msg = f"Failed to create triage_runs row for incident {incident_id}"
        raise RuntimeError(msg)

    return StreamPreparation(
        mode="live",
        incident_id=incident_id,
        fingerprint=incident_row["fingerprint"],
        triage_run_id=run_row["id"],
        run_created_at=run_row["created_at"],
        started_at=started_at,
        initial_state=_build_initial_state(incident_row, log_rows),
    )


async def prepare_triage_stream(
    incident_id: UUID,
    pool: asyncpg.Pool,
) -> StreamPreparation:
    """Prepare either replay data or a short-locked live triage claim before streaming SSE."""
    return await _claim_incident_transaction(incident_id, pool, allow_replay=True)


def extract_trace_id_from_timeline(timeline_events: list[Any]) -> str | None:
    """Extract persisted W3C 32-char hex trace_id from timeline_events metadata."""
    for entry in timeline_events:
        if not isinstance(entry, dict):
            continue
        meta = entry.get("metadata")
        if isinstance(meta, dict):
            raw = meta.get("trace_id")
            if isinstance(raw, str) and len(raw) == 32:
                return raw
    return None


def _attach_trace_id_to_timeline(
    timeline_events: list[Any],
    trace_id: str | None,
) -> list[Any]:
    """Attach trace_id to timeline metadata without altering schema columns."""
    if not trace_id or not timeline_events:
        return timeline_events
    updated = list(timeline_events)
    first = updated[0]
    if isinstance(first, dict):
        first_copy = dict(first)
        meta = dict(first_copy.get("metadata") or {})
        meta["trace_id"] = trace_id
        first_copy["metadata"] = meta
        updated[0] = first_copy
    return updated


async def _record_daily_tokens_safe(
    redis_client: RedisQueueClient | None,
    daily_budget: int,
    total_tokens: int,
) -> None:
    """Best-effort daily token ledger update in Redis when DAILY_TOKEN_BUDGET > 0."""
    if redis_client is None or daily_budget <= 0 or total_tokens <= 0:
        return
    record_fn = getattr(redis_client, "record_daily_tokens", None)
    if not callable(record_fn):
        return
    try:
        await record_fn(tokens=total_tokens, budget=daily_budget)
    except Exception:
        logger.warning("Failed to record daily tokens into Redis (continuing safely)")


async def _persist_triage_outcome(
    *,
    pool: asyncpg.Pool,
    triage_run_id: UUID,
    incident_id: UUID,
    final_status: TriageRunStatus,
    bounded_tool_calls: int,
    retrieval_confidence: float,
    root_cause: str | None,
    evidence_summary: list[Any],
    recommended_actions: list[Any],
    timeline_events: list[Any],
    fallback_reason: str | None,
    completed_at: datetime,
    latency_ms: int,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> None:
    """Persist final triage_runs outcome and release incident 'triaging' lock."""
    next_incident_status = _derive_incident_status(final_status)
    async with pool.acquire(timeout=5.0) as conn, conn.transaction():
        await conn.execute(
            FINALIZE_TRIAGE_RUN_SQL,
            triage_run_id,
            final_status,
            bounded_tool_calls,
            retrieval_confidence,
            root_cause,
            json.dumps(evidence_summary),
            json.dumps(recommended_actions),
            json.dumps(timeline_events),
            fallback_reason,
            completed_at,
            latency_ms,
            max(0, int(input_tokens)),
            max(0, int(output_tokens)),
        )
        await conn.execute(
            FINALIZE_INCIDENT_STATUS_SQL,
            incident_id,
            next_incident_status,
        )


def _events_from_node_update(
    node_name: str,
    delta: dict[str, Any],
    merged_state: dict[str, Any],
) -> list[dict[str, Any]]:
    """Map a single LangGraph node update delta into SSE event dictionaries."""
    latest_timeline = (delta.get("timeline_events") or [{}])[-1]
    timestamp = latest_timeline.get("timestamp") or datetime.now(UTC).isoformat()

    if node_name == "classify_incident":
        return [
            {
                "event": "classified",
                "data": {
                    "step": "classify_incident",
                    "status": "completed",
                    "timestamp": timestamp,
                    "detail": latest_timeline.get("detail", ""),
                    "metadata": latest_timeline.get("metadata", {}),
                },
            }
        ]

    if node_name == "retrieve_runbooks":
        if delta.get("final_status") == "timed_out":
            return [
                {
                    "event": "timed_out",
                    "data": {
                        "step": "retrieve_runbooks",
                        "status": "timed_out",
                        "timestamp": timestamp,
                        "detail": latest_timeline.get("detail", "Runbook retrieval timed out"),
                    },
                }
            ]
        compact_chunks = [
            {
                "title": chunk.get("title"),
                "section": chunk.get("section"),
                "source_path": chunk.get("source_path"),
                "content": str(chunk.get("content", ""))[:600],
                "cosine_similarity": chunk.get("cosine_similarity"),
                "fts_rank": chunk.get("fts_rank"),
                "rrf_score": chunk.get("rrf_score"),
            }
            for chunk in (delta.get("retrieved_chunks") or [])[:4]
        ]
        return [
            {
                "event": "runbooks_retrieved",
                "data": {
                    "step": "retrieve_runbooks",
                    "status": latest_timeline.get("status", "completed"),
                    "timestamp": timestamp,
                    "retrieval_confidence": delta.get("retrieval_confidence", 0.0),
                    "detail": latest_timeline.get("detail", ""),
                    "metadata": latest_timeline.get("metadata", {}),
                    "chunks": compact_chunks,
                },
            }
        ]

    if node_name == "diagnose_with_mcp":
        if delta.get("final_status") == "timed_out":
            return [
                {
                    "event": "timed_out",
                    "data": {
                        "step": "diagnose_with_mcp",
                        "status": "timed_out",
                        "timestamp": timestamp,
                        "detail": latest_timeline.get("detail", "MCP diagnosis timed out"),
                    },
                }
            ]
        tool_history = delta.get("tool_history") or []
        if tool_history:
            last_rec = tool_history[-1]
            return [
                {
                    "event": "mcp_tool_called",
                    "data": {
                        "step": "diagnose_with_mcp",
                        "call_index": last_rec.get("call_index"),
                        "tool_name": last_rec.get("tool_name"),
                        "arguments": last_rec.get("arguments", {}),
                        "output": last_rec.get("output", {}),
                        "status": last_rec.get("status"),
                        "latency_ms": last_rec.get("latency_ms"),
                        "timestamp": timestamp,
                        "detail": latest_timeline.get("detail", ""),
                    },
                }
            ]
        return []

    if node_name == "generate_rca":
        if delta.get("final_status") == "timed_out":
            return [
                {
                    "event": "timed_out",
                    "data": {
                        "step": "generate_rca",
                        "status": "timed_out",
                        "timestamp": timestamp,
                        "detail": latest_timeline.get("detail", "RCA generation timed out"),
                    },
                }
            ]
        rca = delta.get("rca_report")
        if rca is not None:
            return [
                {
                    "event": "rca_generated",
                    "data": {
                        "step": "generate_rca",
                        "status": "completed",
                        "timestamp": timestamp,
                        "root_cause": rca.get("root_cause"),
                        "confidence": rca.get("confidence"),
                        "evidence_summary": rca.get("evidence_summary", []),
                        "recommended_actions": rca.get("recommended_actions", []),
                    },
                }
            ]
        return []

    if node_name == "escalate_fallback":
        return [
            {
                "event": "escalated",
                "data": {
                    "step": "escalate_fallback",
                    "status": "escalated",
                    "timestamp": timestamp,
                    "fallback_reason": delta.get("fallback_reason", ESCALATION_REASON),
                    "retrieval_confidence": merged_state.get("retrieval_confidence", 0.0),
                },
            }
        ]

    return []


def _replay_sse_events(
    prep: StreamPreparation,
    *,
    model_name: str | None = None,
) -> list[dict[str, Any]]:
    """Build deterministic SSE events from a previously completed or escalated triage_run."""
    run = prep.replay_run or {}
    timeline = _decode_json_list(run.get("timeline_events"))
    evidence = _decode_json_list(run.get("evidence_summary"))
    actions = [str(item) for item in _decode_json_list(run.get("recommended_actions"))]
    trace_id = extract_trace_id_from_timeline(timeline)
    in_tokens = max(0, int(run.get("input_tokens") or 0))
    out_tokens = max(0, int(run.get("output_tokens") or 0))
    estimated_cost = estimate_run_cost_usd(model_name, in_tokens, out_tokens)

    events: list[dict[str, Any]] = []
    for entry in timeline:
        step = entry.get("step")
        status_val = entry.get("status")
        metadata = entry.get("metadata") or {}
        ts = entry.get("timestamp")
        if step == "classify_incident":
            events.append({"event": "classified", "data": entry})
        elif step == "retrieve_runbooks":
            events.append(
                {
                    "event": "timed_out" if status_val == "timed_out" else "runbooks_retrieved",
                    "data": {
                        "step": step,
                        "status": status_val,
                        "timestamp": ts,
                        "retrieval_confidence": metadata.get(
                            "retrieval_confidence",
                            run.get("retrieval_confidence"),
                        ),
                        "detail": entry.get("detail", ""),
                        "metadata": metadata,
                    },
                }
            )
        elif step == "diagnose_with_mcp" and metadata.get("tool_name"):
            events.append(
                {
                    "event": "mcp_tool_called",
                    "data": {
                        "step": step,
                        "call_index": metadata.get("call_index"),
                        "tool_name": metadata.get("tool_name"),
                        "arguments": metadata.get("arguments", {}),
                        "status": "ok" if status_val == "completed" else status_val,
                        "latency_ms": metadata.get("latency_ms"),
                        "timestamp": ts,
                        "detail": entry.get("detail", ""),
                    },
                }
            )
        elif step == "generate_rca" and status_val == "completed":
            events.append(
                {
                    "event": "rca_generated",
                    "data": {
                        "step": step,
                        "status": status_val,
                        "timestamp": ts,
                        "root_cause": run.get("root_cause"),
                        "confidence": run.get("retrieval_confidence"),
                        "evidence_summary": evidence,
                        "recommended_actions": actions,
                    },
                }
            )
        elif step == "escalate_fallback":
            events.append(
                {
                    "event": "escalated",
                    "data": {
                        "step": step,
                        "status": "escalated",
                        "timestamp": ts,
                        "fallback_reason": run.get("fallback_reason") or ESCALATION_REASON,
                        "retrieval_confidence": run.get("retrieval_confidence"),
                    },
                }
            )

    events.append(
        {
            "event": "done",
            "data": {
                "triage_run_id": str(run.get("id")),
                "incident_id": str(prep.incident_id),
                "status": run.get("status"),
                "tool_calls_count": int(run.get("tool_calls_count", 0)),
                "retrieval_confidence": (
                    float(run["retrieval_confidence"])
                    if run.get("retrieval_confidence") is not None
                    else None
                ),
                "root_cause": run.get("root_cause"),
                "evidence_summary": evidence,
                "recommended_actions": actions,
                "fallback_reason": run.get("fallback_reason"),
                "latency_ms": run.get("latency_ms"),
                "input_tokens": in_tokens,
                "output_tokens": out_tokens,
                "estimated_cost_usd": estimated_cost,
                "trace_id": trace_id,
                "replayed": True,
            },
        }
    )
    return events


async def stream_incident_triage(
    prep: StreamPreparation,
    pool: asyncpg.Pool,
    deps: AgentDependencies,
    *,
    keepalive_seconds: float = 15.0,
    redis_client: RedisQueueClient | None = None,
    model_name: str | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Yield live LangGraph SSE events or replay persisted events without holding DB locks."""
    if prep.mode == "replay":
        resolved_model = model_name or (deps.settings.llm_model if deps is not None else None)
        for event in _replay_sse_events(prep, model_name=resolved_model):
            yield event
        return

    assert prep.triage_run_id is not None  # noqa: S101 - guaranteed for live mode
    assert prep.initial_state is not None  # noqa: S101 - guaranteed for live mode

    triage_run_id = prep.triage_run_id
    initial_state = prep.initial_state
    started_ns = time.perf_counter_ns()
    max_calls = min(3, max(1, deps.settings.agent_max_tool_calls))
    node_timeout = max(1, deps.settings.agent_node_timeout_seconds)
    workflow_timeout = float(node_timeout * (max_calls + 3) + 5)

    compiled_graph = build_triage_graph(deps)
    final_state: dict[str, Any] = dict(initial_state)
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    final_status: TriageRunStatus = "failed"
    persisted = False

    async def _produce() -> None:
        nonlocal final_status
        try:
            with start_invoke_agent_span(str(prep.incident_id)) as (_agent_span, span_trace_id):
                final_state["trace_id"] = span_trace_id
                run_state: TriageState = {**initial_state, "trace_id": span_trace_id}
                async for update in compiled_graph.astream(
                    run_state,
                    config={"recursion_limit": 12},
                    stream_mode="updates",
                ):
                    for node_name, delta in update.items():
                        if isinstance(delta, dict):
                            final_state.update(delta)
                            for sse_event in _events_from_node_update(
                                node_name, delta, final_state
                            ):
                                await queue.put(sse_event)
                candidate_status = final_state.get("final_status", "failed")
                final_status = (
                    candidate_status
                    if candidate_status in ("completed", "escalated", "timed_out")
                    else "failed"
                )
        except Exception:
            logger.exception("Live SSE stream failed for triage_run=%s", triage_run_id)
            final_status = "failed"
            final_state["timeline_events"] = [
                *final_state.get("timeline_events", []),
                {
                    "step": "triage_runner",
                    "status": "failed",
                    "timestamp": datetime.now(UTC).isoformat(),
                    "detail": f"Triage workflow failed unexpectedly (run_id={triage_run_id})",
                    "metadata": {"triage_run_id": str(triage_run_id)},
                },
            ]
            await queue.put(
                {
                    "event": "failed",
                    "data": {
                        "step": "triage_runner",
                        "status": "failed",
                        "detail": f"Triage workflow failed unexpectedly (run_id={triage_run_id})",
                    },
                }
            )
        finally:
            await queue.put(None)

    producer_task = asyncio.create_task(_produce())
    deadline = asyncio.get_running_loop().time() + workflow_timeout

    try:
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                producer_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await producer_task
                final_status = "timed_out"
                timeout_detail = f"Triage workflow exceeded deadline ({workflow_timeout:.0f}s)"
                final_state["timeline_events"] = [
                    *final_state.get("timeline_events", []),
                    {
                        "step": "triage_runner",
                        "status": "timed_out",
                        "timestamp": datetime.now(UTC).isoformat(),
                        "detail": timeout_detail,
                        "metadata": {"triage_run_id": str(triage_run_id)},
                    },
                ]
                yield {
                    "event": "timed_out",
                    "data": {
                        "step": "triage_runner",
                        "status": "timed_out",
                        "detail": timeout_detail,
                    },
                }
                break

            wait_slice = min(keepalive_seconds, remaining)
            try:
                item = await asyncio.wait_for(queue.get(), timeout=wait_slice)
            except TimeoutError:
                yield {"event": "keepalive", "data": {}}
                continue

            if item is None:
                await producer_task
                break
            yield item

        completed_at = datetime.now(UTC)
        latency_ms = max(0, (time.perf_counter_ns() - started_ns) // 1_000_000)
        bounded_tool_calls = min(max_calls, max(0, int(final_state.get("tool_calls_count", 0))))
        rca = final_state.get("rca_report") or {}
        root_cause = rca.get("root_cause") if final_status == "completed" else None
        evidence_summary = rca.get("evidence_summary", []) if final_status == "completed" else []
        recommended_actions = (
            rca.get("recommended_actions", []) if final_status == "completed" else []
        )
        retrieval_confidence = float(final_state.get("retrieval_confidence", 0.0))
        trace_id = final_state.get("trace_id")
        timeline_events = _attach_trace_id_to_timeline(
            final_state.get("timeline_events", []),
            trace_id,
        )
        fallback_reason = final_state.get("fallback_reason")
        in_tokens = max(0, int(final_state.get("input_tokens", 0) or 0))
        out_tokens = max(0, int(final_state.get("output_tokens", 0) or 0))
        estimated_cost = estimate_run_cost_usd(
            model_name or deps.settings.llm_model,
            in_tokens,
            out_tokens,
        )

        await _persist_triage_outcome(
            pool=pool,
            triage_run_id=triage_run_id,
            incident_id=prep.incident_id,
            final_status=final_status,
            bounded_tool_calls=bounded_tool_calls,
            retrieval_confidence=retrieval_confidence,
            root_cause=root_cause,
            evidence_summary=evidence_summary,
            recommended_actions=recommended_actions,
            timeline_events=timeline_events,
            fallback_reason=fallback_reason,
            completed_at=completed_at,
            latency_ms=latency_ms,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
        )
        persisted = True
        await _record_daily_tokens_safe(
            redis_client,
            deps.settings.daily_token_budget,
            in_tokens + out_tokens,
        )

        yield {
            "event": "done",
            "data": {
                "triage_run_id": str(triage_run_id),
                "incident_id": str(prep.incident_id),
                "status": final_status,
                "tool_calls_count": bounded_tool_calls,
                "retrieval_confidence": retrieval_confidence,
                "root_cause": root_cause,
                "evidence_summary": evidence_summary,
                "recommended_actions": recommended_actions,
                "fallback_reason": fallback_reason,
                "latency_ms": latency_ms,
                "input_tokens": in_tokens,
                "output_tokens": out_tokens,
                "estimated_cost_usd": estimated_cost,
                "trace_id": trace_id,
                "replayed": False,
            },
        }
    finally:
        if not producer_task.done():
            producer_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await producer_task
        if not persisted:
            completed_at = datetime.now(UTC)
            latency_ms = max(0, (time.perf_counter_ns() - started_ns) // 1_000_000)
            in_tokens = max(0, int(final_state.get("input_tokens", 0) or 0))
            out_tokens = max(0, int(final_state.get("output_tokens", 0) or 0))
            cancelled_timeline = _attach_trace_id_to_timeline(
                [
                    *final_state.get("timeline_events", []),
                    {
                        "step": "triage_runner",
                        "status": "failed",
                        "timestamp": completed_at.isoformat(),
                        "detail": "Triage SSE stream disconnected before completion",
                        "metadata": {"triage_run_id": str(triage_run_id)},
                    },
                ],
                final_state.get("trace_id"),
            )
            try:
                await asyncio.shield(
                    _persist_triage_outcome(
                        pool=pool,
                        triage_run_id=triage_run_id,
                        incident_id=prep.incident_id,
                        final_status="failed",
                        bounded_tool_calls=min(
                            max_calls,
                            max(0, int(final_state.get("tool_calls_count", 0))),
                        ),
                        retrieval_confidence=float(final_state.get("retrieval_confidence", 0.0)),
                        root_cause=None,
                        evidence_summary=[],
                        recommended_actions=[],
                        timeline_events=cancelled_timeline,
                        fallback_reason=None,
                        completed_at=completed_at,
                        latency_ms=latency_ms,
                        input_tokens=in_tokens,
                        output_tokens=out_tokens,
                    )
                )
            except Exception:
                logger.exception(
                    "Failed cleanup after SSE disconnect for triage_run=%s",
                    triage_run_id,
                )


async def run_triage_graph(
    deps: AgentDependencies,
    initial_state: TriageState,
) -> dict[str, Any]:
    """Execute compiled LangGraph workflow under an OpenTelemetry `invoke_agent` span."""
    compiled_graph = build_triage_graph(deps)
    max_calls = min(3, max(1, deps.settings.agent_max_tool_calls))
    node_timeout = max(1, deps.settings.agent_node_timeout_seconds)
    workflow_timeout = float(node_timeout * (max_calls + 3) + 5)

    with start_invoke_agent_span(str(initial_state["incident_id"])) as (_span, span_trace_id):
        seeded_state: TriageState = {
            **initial_state,
            "trace_id": span_trace_id or initial_state.get("trace_id"),
        }
        result_state = await asyncio.wait_for(
            compiled_graph.ainvoke(seeded_state, config={"recursion_limit": 12}),
            timeout=workflow_timeout,
        )
        merged = dict(result_state)
        if not merged.get("trace_id") and span_trace_id:
            merged["trace_id"] = span_trace_id
        return merged


async def run_incident_triage(
    incident_id: UUID,
    pool: asyncpg.Pool,
    deps: AgentDependencies,
    *,
    redis_client: RedisQueueClient | None = None,
) -> dict[str, Any]:
    """Execute bounded LangGraph triage for an incident and persist results to PostgreSQL."""
    prep = await _claim_incident_transaction(incident_id, pool, allow_replay=False)
    assert prep.triage_run_id is not None  # noqa: S101
    assert prep.initial_state is not None  # noqa: S101
    assert prep.started_at is not None  # noqa: S101
    assert prep.run_created_at is not None  # noqa: S101

    triage_run_id = prep.triage_run_id
    initial_state = prep.initial_state
    started_at = prep.started_at
    run_created_at = prep.run_created_at
    started_ns = time.perf_counter_ns()

    max_calls = min(3, max(1, deps.settings.agent_max_tool_calls))
    node_timeout = max(1, deps.settings.agent_node_timeout_seconds)
    workflow_timeout = float(node_timeout * (max_calls + 3) + 5)

    final_status: TriageRunStatus = "failed"
    final_state: dict[str, Any] = dict(initial_state)

    try:
        result_state = await run_triage_graph(deps, initial_state)
        final_state = dict(result_state)
        candidate_status = final_state.get("final_status", "failed")
        final_status = (
            candidate_status
            if candidate_status in ("completed", "escalated", "timed_out")
            else "failed"
        )
    except TimeoutError:
        final_status = "timed_out"
        final_state["timeline_events"] = [
            *final_state.get("timeline_events", []),
            {
                "step": "triage_runner",
                "status": "timed_out",
                "timestamp": datetime.now(UTC).isoformat(),
                "detail": f"Triage workflow exceeded deadline ({workflow_timeout:.0f}s)",
                "metadata": {"triage_run_id": str(triage_run_id)},
            },
        ]
    except asyncio.CancelledError:
        completed_at = datetime.now(UTC)
        latency_ms = max(0, (time.perf_counter_ns() - started_ns) // 1_000_000)
        in_tokens = max(0, int(final_state.get("input_tokens", 0) or 0))
        out_tokens = max(0, int(final_state.get("output_tokens", 0) or 0))
        cancelled_timeline = _attach_trace_id_to_timeline(
            [
                *final_state.get("timeline_events", []),
                {
                    "step": "triage_runner",
                    "status": "failed",
                    "timestamp": completed_at.isoformat(),
                    "detail": "Triage workflow cancelled before completion",
                    "metadata": {"triage_run_id": str(triage_run_id)},
                },
            ],
            final_state.get("trace_id"),
        )
        try:
            await asyncio.shield(
                _persist_triage_outcome(
                    pool=pool,
                    triage_run_id=triage_run_id,
                    incident_id=incident_id,
                    final_status="failed",
                    bounded_tool_calls=min(
                        max_calls,
                        max(0, int(final_state.get("tool_calls_count", 0))),
                    ),
                    retrieval_confidence=float(final_state.get("retrieval_confidence", 0.0)),
                    root_cause=None,
                    evidence_summary=[],
                    recommended_actions=[],
                    timeline_events=cancelled_timeline,
                    fallback_reason=None,
                    completed_at=completed_at,
                    latency_ms=latency_ms,
                    input_tokens=in_tokens,
                    output_tokens=out_tokens,
                )
            )
        except Exception:
            logger.exception("Failed cleanup after cancellation for triage_run=%s", triage_run_id)
        raise
    except Exception:
        logger.exception("Triage workflow failed unexpectedly for triage_run=%s", triage_run_id)
        final_status = "failed"
        final_state["timeline_events"] = [
            *final_state.get("timeline_events", []),
            {
                "step": "triage_runner",
                "status": "failed",
                "timestamp": datetime.now(UTC).isoformat(),
                "detail": f"Triage workflow failed unexpectedly (run_id={triage_run_id})",
                "metadata": {"triage_run_id": str(triage_run_id)},
            },
        ]

    completed_at = datetime.now(UTC)
    latency_ms = max(0, (time.perf_counter_ns() - started_ns) // 1_000_000)

    bounded_tool_calls = min(max_calls, max(0, int(final_state.get("tool_calls_count", 0))))
    rca = final_state.get("rca_report") or {}
    root_cause = rca.get("root_cause") if final_status == "completed" else None
    evidence_summary = rca.get("evidence_summary", []) if final_status == "completed" else []
    recommended_actions = (
        rca.get("recommended_actions", []) if final_status == "completed" else []
    )
    retrieval_confidence = float(final_state.get("retrieval_confidence", 0.0))
    trace_id = final_state.get("trace_id")
    timeline_events = _attach_trace_id_to_timeline(
        final_state.get("timeline_events", []),
        trace_id,
    )
    fallback_reason = final_state.get("fallback_reason")
    in_tokens = max(0, int(final_state.get("input_tokens", 0) or 0))
    out_tokens = max(0, int(final_state.get("output_tokens", 0) or 0))
    estimated_cost = estimate_run_cost_usd(deps.settings.llm_model, in_tokens, out_tokens)

    await _persist_triage_outcome(
        pool=pool,
        triage_run_id=triage_run_id,
        incident_id=incident_id,
        final_status=final_status,
        bounded_tool_calls=bounded_tool_calls,
        retrieval_confidence=retrieval_confidence,
        root_cause=root_cause,
        evidence_summary=evidence_summary,
        recommended_actions=recommended_actions,
        timeline_events=timeline_events,
        fallback_reason=fallback_reason,
        completed_at=completed_at,
        latency_ms=latency_ms,
        input_tokens=in_tokens,
        output_tokens=out_tokens,
    )
    await _record_daily_tokens_safe(
        redis_client,
        deps.settings.daily_token_budget,
        in_tokens + out_tokens,
    )

    return {
        "triage_run_id": triage_run_id,
        "incident_id": incident_id,
        "fingerprint": prep.fingerprint,
        "status": final_status,
        "tool_calls_count": bounded_tool_calls,
        "retrieval_confidence": retrieval_confidence,
        "root_cause": root_cause,
        "evidence_summary": evidence_summary,
        "recommended_actions": recommended_actions,
        "timeline_events": timeline_events,
        "fallback_reason": fallback_reason,
        "started_at": started_at,
        "completed_at": completed_at,
        "latency_ms": latency_ms,
        "input_tokens": in_tokens,
        "output_tokens": out_tokens,
        "estimated_cost_usd": estimated_cost,
        "trace_id": trace_id,
        "created_at": run_created_at,
    }
