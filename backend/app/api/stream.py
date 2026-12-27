"""Server-Sent Events (SSE) endpoint with resumable Redis Streams and Postgres replay."""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import AsyncIterator
from typing import Annotated, Any
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from backend.agent.graph import (
    IncidentConflictError,
    IncidentNotFoundError,
    prepare_triage_stream,
    stream_incident_triage,
)
from backend.agent.nodes import AgentDependencies
from backend.app.api.triage import get_agent_dependencies
from backend.app.services.redis_client import RedisQueueClient, get_redis_client
from backend.db.pool import get_db_pool

router = APIRouter(tags=["streaming"])

_VALID_STREAM_ID_RE = re.compile(r"^\d+-\d+$")

SSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def validate_stream_event_id(raw_id: str | None) -> str | None:
    """Validate incoming Last-Event-ID strictly against ^\\d+-\\d+$."""
    if not raw_id:
        return None
    cleaned = raw_id.strip()
    if not _VALID_STREAM_ID_RE.fullmatch(cleaned):
        return None
    return cleaned


def format_sse_frame(
    *,
    event: str,
    data: dict[str, Any],
    event_id: str | int | None = None,
) -> str:
    """Format a single SSE wire frame or `: ping` keepalive comment."""
    if event == "keepalive":
        return ": ping\n\n"
    payload = json.dumps(data, default=str)
    parts: list[str] = []
    if event_id is not None:
        parts.append(f"id: {event_id}")
    parts.append(f"event: {event}")
    parts.append(f"data: {payload}")
    return "\n".join(parts) + "\n\n"


async def _resolve_live_deps(request: Request, pool: asyncpg.Pool) -> AgentDependencies:
    """Resolve AgentDependencies respecting FastAPI test dependency_overrides."""
    override = request.app.dependency_overrides.get(get_agent_dependencies)
    if override is not None:
        maybe_deps = override()
        if inspect.isawaitable(maybe_deps):
            return await maybe_deps  # type: ignore[no-any-return]
        return maybe_deps  # type: ignore[no-any-return]
    return await get_agent_dependencies(request, pool)


def _resolve_optional_redis_client(request: Request) -> RedisQueueClient | None:
    """Resolve RedisQueueClient if configured, honoring dependency overrides without raising."""
    override = request.app.dependency_overrides.get(get_redis_client)
    if override is not None:
        try:
            candidate = override()
            return candidate  # type: ignore[no-any-return]
        except Exception:
            return None
    return getattr(request.app.state, "redis_client", None)


async def _append_event_to_redis(
    redis_client: RedisQueueClient | None,
    incident_id: UUID,
    event_name: str,
    data: dict[str, Any],
) -> str | None:
    """Record live SSE frame to Redis Stream when available, failing open on errors."""
    if redis_client is None:
        return None
    append_fn = getattr(redis_client, "append_stream_event", None)
    if not callable(append_fn):
        return None
    maybe_coro = append_fn(incident_id, event_name, data)
    if inspect.isawaitable(maybe_coro):
        res = await maybe_coro
        return str(res) if res else None
    return None


@router.get(
    "/incidents/{incident_id}/stream",
    responses={
        200: {"content": {"text/event-stream": {}}, "description": "Live or replayed SSE stream."},
        404: {"description": "Incident not found."},
        409: {
            "description": "Incident already triaging, resolved, or active fingerprint conflict."
        },
        503: {"description": "Database or LLM service unavailable."},
    },
)
async def stream_incident(
    incident_id: UUID,
    request: Request,
    pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    last_event_id_header: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    last_event_id_query: Annotated[str | None, Query(alias="last_event_id")] = None,
) -> StreamingResponse:
    """Stream live LangGraph updates or resume missed events from Redis Streams / Postgres."""
    effective_last_id = validate_stream_event_id(last_event_id_header) or validate_stream_event_id(
        last_event_id_query
    )
    redis_client = _resolve_optional_redis_client(request)

    # Check Redis Streams first when client reconnects with Last-Event-ID
    if effective_last_id is not None and redis_client is not None:
        read_fn = getattr(redis_client, "read_stream_events", None)
        if callable(read_fn):
            missed_coro = read_fn(incident_id, last_id=effective_last_id, count=100)
            missed_events = await missed_coro if inspect.isawaitable(missed_coro) else []
            if missed_events:

                async def redis_resume_generator() -> AsyncIterator[str]:
                    for entry in missed_events:
                        if await request.is_disconnected():
                            break
                        yield format_sse_frame(
                            event=str(entry.get("event", "message")),
                            data=dict(entry.get("data") or {}),
                            event_id=str(entry.get("id", "")),
                        )

                return StreamingResponse(
                    redis_resume_generator(),
                    media_type="text/event-stream",
                    headers=SSE_HEADERS,
                )

            existing_coro = read_fn(incident_id, last_id="0-0", count=1)
            existing_events = await existing_coro if inspect.isawaitable(existing_coro) else []
            if existing_events:
                # Stream exists in Redis and client already consumed up to latest entry
                async def empty_resume_generator() -> AsyncIterator[str]:
                    if False:
                        yield ""

                return StreamingResponse(
                    empty_resume_generator(),
                    media_type="text/event-stream",
                    headers=SSE_HEADERS,
                )

    try:
        prep = await prepare_triage_stream(incident_id, pool)
    except IncidentNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except IncidentConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    deps: AgentDependencies | None = None
    if prep.mode == "live":
        deps = await _resolve_live_deps(request, pool)

    settings_obj = getattr(request.app.state, "settings", None)
    model_name = getattr(settings_obj, "llm_model", None)

    async def event_generator() -> AsyncIterator[str]:
        if prep.mode == "replay":
            assert prep.replay_run is not None  # noqa: S101
            stream = stream_incident_triage(
                prep,
                pool=pool,
                deps=deps,  # type: ignore[arg-type]
                model_name=model_name,
            )
        else:
            assert deps is not None  # noqa: S101
            stream = stream_incident_triage(
                prep,
                pool=pool,
                deps=deps,
                redis_client=redis_client,
                model_name=model_name,
            )

        seq = 0
        skip_ordinal = 0
        if prep.mode == "replay" and effective_last_id is not None:
            left_part, right_part = effective_last_id.split("-", 1)
            if right_part == "0" and left_part.isdigit():
                candidate_idx = int(left_part)
                if candidate_idx <= 50:
                    skip_ordinal = candidate_idx

        try:
            async for item in stream:
                if await request.is_disconnected():
                    break
                event_name = str(item.get("event", "message"))
                data = dict(item.get("data") or {})
                if event_name == "keepalive":
                    yield format_sse_frame(event="keepalive", data={})
                    continue

                seq += 1
                if prep.mode == "replay" and skip_ordinal and seq <= skip_ordinal:
                    continue

                stream_id: str | None = None
                if prep.mode == "live":
                    stream_id = await _append_event_to_redis(
                        redis_client,
                        incident_id,
                        event_name,
                        data,
                    )
                yield format_sse_frame(
                    event=event_name,
                    data=data,
                    event_id=stream_id or f"{seq}-0",
                )
        finally:
            await stream.aclose()  # type: ignore[attr-defined]

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )
