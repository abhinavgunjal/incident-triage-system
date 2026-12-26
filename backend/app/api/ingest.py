"""Log ingestion router and alert-storm deduplication logic."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, status

from backend.app.models.incident import (
    IncidentSeverity,
    IngestedIncidentSummary,
    IngestLogsRequest,
    IngestLogsResponse,
    LogEventIn,
)
from backend.app.services.fingerprint import build_incident_title, compute_fingerprint
from backend.app.services.redis_client import RedisQueueClient, get_redis_client
from backend.db.pool import get_db_pool

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ingestion"])

INCIDENT_TRIGGER_LEVELS = frozenset({"ERROR", "FATAL"})

UPSERT_ACTIVE_INCIDENT_SQL = """
INSERT INTO incidents (
    fingerprint,
    title,
    service,
    environment,
    severity,
    status,
    first_seen_at,
    last_seen_at,
    event_count
)
VALUES ($1, $2, $3, $4, $5, 'open', $6, $7, $8)
ON CONFLICT (fingerprint) WHERE status IN ('open', 'triaging')
DO UPDATE SET
    last_seen_at = GREATEST(incidents.last_seen_at, EXCLUDED.last_seen_at),
    first_seen_at = LEAST(incidents.first_seen_at, EXCLUDED.first_seen_at),
    event_count = incidents.event_count + EXCLUDED.event_count,
    severity = CASE
        WHEN EXCLUDED.severity < incidents.severity THEN EXCLUDED.severity
        ELSE incidents.severity
    END,
    updated_at = NOW()
RETURNING id, fingerprint, service, severity, status, event_count, (xmax = 0) AS is_new;
"""

INSERT_LOG_EVENT_SQL = """
INSERT INTO log_events (
    incident_id,
    fingerprint,
    service,
    environment,
    level,
    trace_id,
    request_id,
    message,
    error_type,
    stack_trace,
    attributes,
    occurred_at
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11::jsonb, $12);
"""


@dataclass
class _IncidentGroup:
    """Mutable batch accumulator for grouping alert-storm logs before DB upsert."""

    fingerprint: str
    title: str
    service: str
    environment: str
    severity: IncidentSeverity
    first_seen_at: datetime
    last_seen_at: datetime
    event_count: int = 0

    def record(self, occurred_at: datetime, severity: IncidentSeverity) -> None:
        self.event_count += 1
        if occurred_at < self.first_seen_at:
            self.first_seen_at = occurred_at
        if occurred_at > self.last_seen_at:
            self.last_seen_at = occurred_at
        if severity < self.severity:
            self.severity = severity


def _severity_for_level(level: str) -> IncidentSeverity:
    """Map log severity level to incident severity ('sev1' for FATAL, 'sev2' for ERROR)."""
    return "sev1" if level == "FATAL" else "sev2"


def _group_incident_candidates(
    logs: list[LogEventIn],
    fingerprints: list[str],
) -> dict[str, _IncidentGroup]:
    """Group ERROR/FATAL log events in a batch by deterministic fingerprint."""
    groups: dict[str, _IncidentGroup] = {}
    for log, fp in zip(logs, fingerprints, strict=True):
        if log.level not in INCIDENT_TRIGGER_LEVELS:
            continue
        severity = _severity_for_level(log.level)
        if fp not in groups:
            groups[fp] = _IncidentGroup(
                fingerprint=fp,
                title=build_incident_title(log),
                service=log.service,
                environment=log.environment,
                severity=severity,
                first_seen_at=log.occurred_at,
                last_seen_at=log.occurred_at,
                event_count=1,
            )
        else:
            groups[fp].record(log.occurred_at, severity)
    return groups


async def ingest_log_batch(
    logs: list[LogEventIn],
    pool: asyncpg.Pool,
    redis_client: RedisQueueClient,
) -> IngestLogsResponse:
    """Persist logs, upsert active incidents by fingerprint, and enqueue new incident IDs."""
    fingerprints = [
        compute_fingerprint(
            service=log.service,
            environment=log.environment,
            error_type=log.error_type,
            message=log.message,
            stack_trace=log.stack_trace,
        )
        for log in logs
    ]
    groups = _group_incident_candidates(logs, fingerprints)

    upserted_rows: list[dict[str, Any]] = []
    incident_id_by_fp: dict[str, UUID] = {}

    async with pool.acquire(timeout=5.0) as conn, conn.transaction():
        for fp, group in sorted(groups.items()):
            row = await conn.fetchrow(
                UPSERT_ACTIVE_INCIDENT_SQL,
                fp,
                group.title,
                group.service,
                group.environment,
                group.severity,
                group.first_seen_at,
                group.last_seen_at,
                group.event_count,
            )
            if row is None:
                msg = f"Incident upsert returned no row for fingerprint {fp}"
                raise RuntimeError(msg)
            row_dict = dict(row)
            upserted_rows.append(row_dict)
            incident_id_by_fp[fp] = row_dict["id"]

        log_records = [
            (
                incident_id_by_fp.get(fp) if log.level in INCIDENT_TRIGGER_LEVELS else None,
                fp,
                log.service,
                log.environment,
                log.level,
                log.trace_id,
                log.request_id,
                log.message,
                log.error_type,
                log.stack_trace,
                json.dumps(log.attributes, allow_nan=False),
                log.occurred_at,
            )
            for log, fp in zip(logs, fingerprints, strict=True)
        ]
        await conn.executemany(INSERT_LOG_EVENT_SQL, log_records)

    new_incident_ids = [row["id"] for row in upserted_rows if row["is_new"]]
    if new_incident_ids:
        try:
            await redis_client.enqueue_incidents(new_incident_ids)
        except Exception as exc:
            logger.exception("Failed to enqueue %d incident(s) to Redis", len(new_incident_ids))
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Logs stored, but failed to enqueue new incident(s) for triage.",
            ) from exc

    summaries = [
        IngestedIncidentSummary(
            incident_id=row["id"],
            fingerprint=row["fingerprint"],
            service=row["service"],
            severity=row["severity"],
            status=row["status"],
            is_new=bool(row["is_new"]),
            event_count=int(row["event_count"]),
            queued_for_triage=bool(row["is_new"]),
        )
        for row in upserted_rows
    ]
    created_count = sum(1 for item in summaries if item.is_new)
    return IngestLogsResponse(
        ingested_events=len(logs),
        incidents_affected=len(summaries),
        incidents_created=created_count,
        incidents_queued=created_count,
        incidents=summaries,
    )


@router.post(
    "/logs/ingest",
    response_model=IngestLogsResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        503: {"description": "Database or Redis queue temporarily unavailable."},
    },
)
async def ingest_logs(
    payload: IngestLogsRequest,
    pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    redis_client: Annotated[RedisQueueClient, Depends(get_redis_client)],
) -> IngestLogsResponse:
    """Ingest a batch of structured logs and deduplicate active incidents."""
    return await ingest_log_batch(payload.logs, pool=pool, redis_client=redis_client)
