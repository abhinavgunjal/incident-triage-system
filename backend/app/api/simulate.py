"""One-click synthetic failure simulation endpoint for dashboard demos and evals."""

from __future__ import annotations

import secrets
from typing import Annotated

import asyncpg
from evals.generate_logs import SCENARIO_SPECS, generate_logs
from fastapi import APIRouter, Depends, Query, status

from backend.app.api.ingest import ingest_log_batch
from backend.app.models.incident import LogEventIn
from backend.app.models.triage import ScenarioName, SimulateScenarioResponse
from backend.app.services.redis_client import RedisQueueClient, get_redis_client
from backend.db.pool import get_db_pool

router = APIRouter(tags=["simulation"])


@router.post(
    "/simulate/{scenario}",
    response_model=SimulateScenarioResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        422: {"description": "Unsupported scenario identifier."},
        503: {"description": "Database or Redis queue temporarily unavailable."},
    },
)
async def simulate_scenario(
    scenario: ScenarioName,
    pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    redis_client: Annotated[RedisQueueClient, Depends(get_redis_client)],
    seed: Annotated[int | None, Query(ge=0, le=2_147_483_647)] = None,
) -> SimulateScenarioResponse:
    """Generate a synthetic burst for an allowlisted scenario and ingest it for triage."""
    effective_seed = seed if seed is not None else secrets.randbelow(1_000_000)
    events, _ = generate_logs(scenario=scenario, seed=effective_seed, events_per_scenario=20)
    log_models = [LogEventIn.model_validate(event.to_dict()) for event in events]
    ingest_result = await ingest_log_batch(log_models, pool=pool, redis_client=redis_client)

    primary_service = SCENARIO_SPECS[scenario].primary_service
    chosen = next(
        (item for item in ingest_result.incidents if item.service == primary_service),
        ingest_result.incidents[0],
    )
    return SimulateScenarioResponse(
        incident_id=chosen.incident_id,
        scenario=scenario,
        event_count=ingest_result.ingested_events,
        incidents_affected=ingest_result.incidents_affected,
    )
