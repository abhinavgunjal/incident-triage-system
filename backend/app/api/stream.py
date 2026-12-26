"""Server-Sent Events (SSE) endpoint for live triage timeline streaming and replay."""

from __future__ import annotations

import inspect
import json
from collections.abc import AsyncIterator
from typing import Annotated, Any
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from backend.agent.graph import (
    IncidentConflictError,
    IncidentNotFoundError,
    prepare_triage_stream,
    stream_incident_triage,
)
from backend.agent.nodes import AgentDependencies
from backend.app.api.triage import get_agent_dependencies
from backend.db.pool import get_db_pool

router = APIRouter(tags=["streaming"])

SSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def format_sse_frame(
    *,
    event: str,
    data: dict[str, Any],
    event_id: int | None = None,
) -> str:
    """Format a single SSE wire frame or comment keepalive."""
    if event == "keepalive":
        return ": keepalive\n\n"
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
) -> StreamingResponse:
    """Stream live LangGraph triage updates or replay a completed/escalated run via SSE."""
    try:
        prep = await prepare_triage_stream(incident_id, pool)
    except IncidentNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except IncidentConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    deps: AgentDependencies | None = None
    if prep.mode == "live":
        deps = await _resolve_live_deps(request, pool)

    async def event_generator() -> AsyncIterator[str]:
        if prep.mode == "replay":
            assert prep.replay_run is not None  # noqa: S101
            # Replay requires no Gemini client; pass a placeholder only for typing
            stream = stream_incident_triage(prep, pool=pool, deps=deps)  # type: ignore[arg-type]
        else:
            assert deps is not None  # noqa: S101
            stream = stream_incident_triage(prep, pool=pool, deps=deps)

        seq = 0
        try:
            async for item in stream:
                if await request.is_disconnected():
                    break
                event_name = str(item.get("event", "message"))
                data = dict(item.get("data") or {})
                if event_name == "keepalive":
                    yield format_sse_frame(event="keepalive", data={})
                else:
                    seq += 1
                    yield format_sse_frame(event=event_name, data=data, event_id=seq)
        finally:
            await stream.aclose()  # type: ignore[attr-defined]

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )
