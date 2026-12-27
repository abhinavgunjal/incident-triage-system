"""Triage API endpoints for triggering LangGraph RCA and inspecting incident runs."""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from google import genai

from backend.agent.graph import (
    IncidentConflictError,
    IncidentNotFoundError,
    extract_trace_id_from_timeline,
    run_incident_triage,
)
from backend.agent.nodes import AgentDependencies
from backend.app.config import Settings
from backend.app.models.incident import IncidentSeverity, IncidentStatus
from backend.app.models.triage import (
    EvidenceCitation,
    IncidentDetailResponse,
    IncidentListItem,
    IncidentListResponse,
    IncidentStatusUpdateResponse,
    IncidentVerdictRequest,
    TimelineEvent,
    TriageRunResponse,
    TriageVerdictResponse,
    UpdateIncidentStatusRequest,
)
from backend.app.observability.cost import estimate_run_cost_usd
from backend.app.services.embeddings import GeminiEmbeddingClient, build_gemini_http_options
from backend.app.services.redis_client import RedisQueueClient, get_redis_client
from backend.app.services.retrieval import HybridRetriever
from backend.db.pool import get_db_pool
from backend.mcp_server.server import mcp_server

router = APIRouter(tags=["triage"])

SELECT_INCIDENT_DETAIL_SQL = """
SELECT
    id,
    fingerprint,
    external_fingerprint,
    title,
    service,
    environment,
    severity,
    status,
    first_seen_at,
    last_seen_at,
    acknowledged_at,
    resolved_at,
    event_count,
    created_at,
    updated_at
FROM incidents
WHERE id = $1;
"""

SELECT_LATEST_TRIAGE_RUN_SQL = """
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
    started_at,
    completed_at,
    latency_ms,
    human_verdict,
    verdict_note,
    verdict_at,
    input_tokens,
    output_tokens,
    created_at
FROM triage_runs
WHERE incident_id = $1
ORDER BY created_at DESC, id DESC
LIMIT 1;
"""

SELECT_RECENT_INCIDENTS_SQL = """
SELECT
    i.id,
    i.fingerprint,
    i.title,
    i.service,
    i.environment,
    i.severity,
    i.status,
    i.event_count,
    i.first_seen_at,
    i.last_seen_at,
    i.acknowledged_at,
    i.resolved_at,
    i.created_at,
    tr.status AS latest_triage_status,
    tr.root_cause AS latest_root_cause,
    tr.fallback_reason AS latest_fallback_reason,
    tr.tool_calls_count AS latest_tool_calls_count,
    tr.retrieval_confidence AS latest_retrieval_confidence,
    tr.human_verdict AS human_verdict
FROM incidents i
LEFT JOIN LATERAL (
    SELECT
        status,
        root_cause,
        fallback_reason,
        tool_calls_count,
        retrieval_confidence,
        human_verdict
    FROM triage_runs
    WHERE incident_id = i.id
    ORDER BY created_at DESC, id DESC
    LIMIT 1
) tr ON TRUE
WHERE ($2::text IS NULL OR i.status = $2)
  AND ($3::text IS NULL OR i.service = $3)
  AND ($4::text IS NULL OR i.severity = $4)
ORDER BY i.created_at DESC, i.id DESC
LIMIT $1;
"""

SELECT_INCIDENT_STATUS_FOR_UPDATE_SQL = """
SELECT id, fingerprint, status, acknowledged_at, resolved_at
FROM incidents
WHERE id = $1
FOR UPDATE;
"""

UPDATE_INCIDENT_LIFECYCLE_SQL = """
UPDATE incidents
SET status = $2,
    acknowledged_at = CASE
        WHEN $2 = 'acknowledged' THEN COALESCE(acknowledged_at, NOW())
        ELSE acknowledged_at
    END,
    resolved_at = CASE
        WHEN $2 = 'resolved' THEN COALESCE(resolved_at, NOW())
        WHEN $2 IN ('open', 'acknowledged') THEN NULL
        ELSE resolved_at
    END,
    updated_at = NOW()
WHERE id = $1
RETURNING id, status, acknowledged_at, resolved_at, updated_at;
"""

CHECK_INCIDENT_EXISTS_SQL = """
SELECT id FROM incidents WHERE id = $1;
"""

RECORD_LATEST_TRIAGE_VERDICT_SQL = """
UPDATE triage_runs
SET human_verdict = $2,
    verdict_note = $3,
    verdict_at = NOW()
WHERE id = (
    SELECT id
    FROM triage_runs
    WHERE incident_id = $1
    ORDER BY created_at DESC, id DESC
    LIMIT 1
)
RETURNING id, incident_id, human_verdict, verdict_note, verdict_at;
"""


def _optional_col(row: Any, key: str) -> Any:
    """Safely read optional migration columns across asyncpg.Record and test dict mocks."""
    return row[key] if key in row else None


def _decode_json_list(raw: Any) -> list[Any]:
    """Decode JSONB array returned either as Python list or JSON string by asyncpg."""
    if raw is None:
        return []
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    return list(raw)


async def _get_or_create_gemini_client(request: Request, settings: Settings) -> Any:
    """Safely fetch or lazily construct the app-level Gemini client under an async lock."""
    client = getattr(request.app.state, "gemini_client", None)
    if client is not None:
        return client

    lock: asyncio.Lock | None = getattr(request.app.state, "gemini_client_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        request.app.state.gemini_client_lock = lock

    async with lock:
        client = getattr(request.app.state, "gemini_client", None)
        if client is not None:
            return client
        try:
            api_key = settings.require_gemini_api_key()
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="LLM client is not configured.",
            ) from exc
        client = genai.Client(
            api_key=api_key,
            http_options=build_gemini_http_options(settings.agent_node_timeout_seconds),
        )
        request.app.state.gemini_client = client
        return client


async def get_agent_dependencies(
    request: Request,
    pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
) -> AgentDependencies:
    """Build AgentDependencies using the app-scoped Gemini client and DB pool."""
    settings: Settings = request.app.state.settings
    gemini_client = await _get_or_create_gemini_client(request, settings)
    embedder = GeminiEmbeddingClient(
        model=settings.embedding_model,
        output_dimensionality=settings.embedding_dim,
        timeout_seconds=float(settings.agent_node_timeout_seconds),
        client=gemini_client,
    )
    retriever = HybridRetriever(pool=pool, embedding_client=embedder)
    return AgentDependencies(
        settings=settings,
        retriever=retriever,
        mcp_server=mcp_server,
        gemini_client=gemini_client,
    )


@router.get(
    "/incidents",
    response_model=IncidentListResponse,
    responses={
        503: {"description": "Database temporarily unavailable."},
    },
)
async def list_incidents(
    pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    incident_status: Annotated[IncidentStatus | None, Query(alias="status")] = None,
    service: Annotated[str | None, Query(max_length=128)] = None,
    severity: Annotated[IncidentSeverity | None, Query()] = None,
) -> IncidentListResponse:
    """List recent incidents newest-first with optional filters and triage verdict summary."""
    clean_service = service.strip() if isinstance(service, str) and service.strip() else None
    async with pool.acquire(timeout=5.0) as conn:
        rows = await conn.fetch(
            SELECT_RECENT_INCIDENTS_SQL,
            limit,
            incident_status,
            clean_service,
            severity,
        )

    items = [
        IncidentListItem(
            id=row["id"],
            fingerprint=row["fingerprint"],
            title=row["title"],
            service=row["service"],
            environment=row["environment"],
            severity=row["severity"],
            status=row["status"],
            event_count=int(row["event_count"]),
            first_seen_at=row["first_seen_at"],
            last_seen_at=row["last_seen_at"],
            acknowledged_at=_optional_col(row, "acknowledged_at"),
            resolved_at=_optional_col(row, "resolved_at"),
            created_at=row["created_at"],
            latest_triage_status=row["latest_triage_status"],
            latest_root_cause=row["latest_root_cause"],
            latest_fallback_reason=row["latest_fallback_reason"],
            latest_tool_calls_count=(
                int(row["latest_tool_calls_count"])
                if row["latest_tool_calls_count"] is not None
                else None
            ),
            latest_retrieval_confidence=(
                float(row["latest_retrieval_confidence"])
                if row["latest_retrieval_confidence"] is not None
                else None
            ),
            human_verdict=_optional_col(row, "human_verdict"),
        )
        for row in rows
    ]
    return IncidentListResponse(count=len(items), incidents=items)


def _resolve_optional_redis(request: Request) -> RedisQueueClient | None:
    """Resolve RedisQueueClient safely without failing if Redis is omitted."""
    override = request.app.dependency_overrides.get(get_redis_client)
    if override is not None:
        try:
            return override()  # type: ignore[no-any-return]
        except Exception:
            return None
    return getattr(request.app.state, "redis_client", None)


@router.post(
    "/incidents/{incident_id}/triage",
    response_model=TriageRunResponse,
    responses={
        404: {"description": "Incident not found."},
        409: {
            "description": "Incident already triaging, resolved, or active fingerprint conflict."
        },
        503: {"description": "Database or LLM service unavailable."},
    },
)
async def trigger_incident_triage(
    incident_id: UUID,
    request: Request,
    pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    deps: Annotated[AgentDependencies, Depends(get_agent_dependencies)],
) -> TriageRunResponse:
    """Trigger bounded LangGraph triage for an incident and return the recorded run."""
    redis_client = _resolve_optional_redis(request)
    try:
        result = await run_incident_triage(
            incident_id,
            pool=pool,
            deps=deps,
            redis_client=redis_client,
        )
    except IncidentNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except IncidentConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return TriageRunResponse(**result)


@router.get(
    "/incidents/{incident_id}",
    response_model=IncidentDetailResponse,
    responses={
        404: {"description": "Incident not found."},
        503: {"description": "Database temporarily unavailable."},
    },
)
async def get_incident_detail(
    incident_id: UUID,
    request: Request,
    pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
) -> IncidentDetailResponse:
    """Fetch incident metadata alongside its latest triage run and timeline."""
    async with pool.acquire(timeout=5.0) as conn:
        incident_row = await conn.fetchrow(SELECT_INCIDENT_DETAIL_SQL, incident_id)
        if incident_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Incident {incident_id} not found",
            )
        run_row = await conn.fetchrow(SELECT_LATEST_TRIAGE_RUN_SQL, incident_id)

    latest_run: TriageRunResponse | None = None
    timeline_events: list[TimelineEvent] = []
    if run_row is not None:
        raw_timeline = _decode_json_list(run_row["timeline_events"])
        timeline_events = [TimelineEvent.model_validate(item) for item in raw_timeline]
        raw_citations = _decode_json_list(run_row["evidence_summary"])
        citations = [EvidenceCitation.model_validate(item) for item in raw_citations]
        settings: Settings | None = getattr(request.app.state, "settings", None)
        model_name = settings.llm_model if settings is not None else None
        raw_in_tok = _optional_col(run_row, "input_tokens")
        raw_out_tok = _optional_col(run_row, "output_tokens")
        in_tokens = int(raw_in_tok) if raw_in_tok is not None else None
        out_tokens = int(raw_out_tok) if raw_out_tok is not None else None
        estimated_cost = (
            estimate_run_cost_usd(model_name, in_tokens or 0, out_tokens or 0)
            if (in_tokens is not None or out_tokens is not None)
            else None
        )
        latest_run = TriageRunResponse(
            triage_run_id=run_row["id"],
            incident_id=run_row["incident_id"],
            fingerprint=run_row["fingerprint"],
            status=run_row["status"],
            tool_calls_count=int(run_row["tool_calls_count"]),
            retrieval_confidence=(
                float(run_row["retrieval_confidence"])
                if run_row["retrieval_confidence"] is not None
                else None
            ),
            root_cause=run_row["root_cause"],
            evidence_summary=citations,
            recommended_actions=[
                str(item) for item in _decode_json_list(run_row["recommended_actions"])
            ],
            timeline_events=timeline_events,
            fallback_reason=run_row["fallback_reason"],
            started_at=run_row["started_at"],
            completed_at=run_row["completed_at"],
            latency_ms=run_row["latency_ms"],
            human_verdict=_optional_col(run_row, "human_verdict"),
            verdict_note=_optional_col(run_row, "verdict_note"),
            verdict_at=_optional_col(run_row, "verdict_at"),
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            estimated_cost_usd=estimated_cost,
            trace_id=extract_trace_id_from_timeline(raw_timeline),
            created_at=run_row["created_at"],
        )

    return IncidentDetailResponse(
        id=incident_row["id"],
        fingerprint=incident_row["fingerprint"],
        external_fingerprint=_optional_col(incident_row, "external_fingerprint"),
        title=incident_row["title"],
        service=incident_row["service"],
        environment=incident_row["environment"],
        severity=incident_row["severity"],
        status=incident_row["status"],
        first_seen_at=incident_row["first_seen_at"],
        last_seen_at=incident_row["last_seen_at"],
        acknowledged_at=_optional_col(incident_row, "acknowledged_at"),
        resolved_at=_optional_col(incident_row, "resolved_at"),
        event_count=int(incident_row["event_count"]),
        created_at=incident_row["created_at"],
        updated_at=incident_row["updated_at"],
        latest_triage_run=latest_run,
        timeline_events=timeline_events,
    )


@router.patch(
    "/incidents/{incident_id}/status",
    response_model=IncidentStatusUpdateResponse,
    responses={
        404: {"description": "Incident not found."},
        409: {"description": "Invalid lifecycle transition or active fingerprint conflict."},
        503: {"description": "Database temporarily unavailable."},
    },
)
async def update_incident_status(
    incident_id: UUID,
    payload: UpdateIncidentStatusRequest,
    pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
) -> IncidentStatusUpdateResponse:
    """Transition incident lifecycle status between open, acknowledged, and resolved."""
    async with pool.acquire(timeout=5.0) as conn, conn.transaction():
        current = await conn.fetchrow(SELECT_INCIDENT_STATUS_FOR_UPDATE_SQL, incident_id)
        if current is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Incident {incident_id} not found",
            )
        current_status = str(current["status"])
        if current_status == "triaging":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot manually transition an incident while triage is actively running.",
            )
        if current_status == "resolved" and payload.status == "acknowledged":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Resolved incident must be reopened to 'open' before acknowledging.",
            )
        try:
            updated = await conn.fetchrow(
                UPDATE_INCIDENT_LIFECYCLE_SQL,
                incident_id,
                payload.status,
            )
        except asyncpg.UniqueViolationError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Another active incident already owns this fingerprint.",
            ) from exc

    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Failed to update incident status.",
        )
    return IncidentStatusUpdateResponse(
        id=updated["id"],
        status=updated["status"],
        acknowledged_at=updated["acknowledged_at"],
        resolved_at=updated["resolved_at"],
        updated_at=updated["updated_at"],
    )


@router.post(
    "/incidents/{incident_id}/verdict",
    response_model=TriageVerdictResponse,
    responses={
        404: {"description": "Incident not found."},
        409: {"description": "No triage run exists for this incident yet."},
        503: {"description": "Database temporarily unavailable."},
    },
)
async def submit_incident_verdict(
    incident_id: UUID,
    payload: IncidentVerdictRequest,
    pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
) -> TriageVerdictResponse:
    """Record operator confirmation or override verdict on the latest triage run."""
    async with pool.acquire(timeout=5.0) as conn, conn.transaction():
        inc_exists = await conn.fetchrow(CHECK_INCIDENT_EXISTS_SQL, incident_id)
        if inc_exists is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Incident {incident_id} not found",
            )
        verdict_row = await conn.fetchrow(
            RECORD_LATEST_TRIAGE_VERDICT_SQL,
            incident_id,
            payload.verdict,
            payload.note,
        )
    if verdict_row is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No triage run exists for this incident yet.",
        )
    return TriageVerdictResponse(
        triage_run_id=verdict_row["id"],
        incident_id=verdict_row["incident_id"],
        human_verdict=verdict_row["human_verdict"],
        verdict_note=verdict_row["verdict_note"],
        verdict_at=verdict_row["verdict_at"],
    )
