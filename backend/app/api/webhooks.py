"""Prometheus Alertmanager v4 webhook receiver with idempotent dedup & resolution."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from typing import Annotated, Any, Literal
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from backend.app.api.ingest import ingest_log_batch
from backend.app.config import Settings
from backend.app.models.incident import LogEventIn
from backend.app.services.fingerprint import compute_fingerprint
from backend.app.services.redis_client import RedisQueueClient, get_redis_client
from backend.db.pool import get_db_pool

logger = logging.getLogger(__name__)

router = APIRouter(tags=["webhooks"])

FIND_ACTIVE_BY_EXT_FP_SQL = """
SELECT id, fingerprint, status
FROM incidents
WHERE external_fingerprint = $1
  AND status IN ('open', 'triaging', 'acknowledged')
ORDER BY created_at DESC
LIMIT 1;
"""

BUMP_ACKNOWLEDGED_INCIDENT_SQL = """
UPDATE incidents
SET last_seen_at = GREATEST(last_seen_at, $2),
    event_count = event_count + 1,
    updated_at = NOW()
WHERE id = $1
RETURNING id;
"""

INSERT_ACKNOWLEDGED_ALERT_LOG_SQL = """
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

SET_EXTERNAL_FINGERPRINT_SQL = """
UPDATE incidents
SET external_fingerprint = $2, updated_at = NOW()
WHERE id = $1
  AND (external_fingerprint IS NULL OR external_fingerprint = $2);
"""

RESOLVE_BY_EXT_OR_FP_SQL = """
UPDATE incidents
SET status = 'resolved',
    resolved_at = COALESCE(resolved_at, NOW()),
    updated_at = NOW()
WHERE (external_fingerprint = $1 OR fingerprint = $2)
  AND status IN ('open', 'triaging', 'acknowledged', 'escalated')
RETURNING id;
"""


class AlertmanagerAlert(BaseModel):
    """Single alert item in a Prometheus Alertmanager v4 webhook payload."""

    model_config = ConfigDict(extra="ignore")

    status: Literal["firing", "resolved"]
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    fingerprint: str = Field(min_length=1, max_length=128)
    startsAt: AwareDatetime
    endsAt: AwareDatetime | None = None
    generatorURL: str | None = Field(default=None, max_length=1024)


class AlertmanagerWebhookPayload(BaseModel):
    """Prometheus Alertmanager v4 webhook envelope."""

    model_config = ConfigDict(extra="ignore")

    version: Literal["4"] = "4"
    groupKey: str = Field(min_length=1, max_length=512)
    status: Literal["firing", "resolved"]
    alerts: list[AlertmanagerAlert] = Field(..., min_length=1, max_length=100)


class AlertmanagerWebhookResponse(BaseModel):
    """Idempotent webhook ingestion & resolution summary."""

    status: Literal["ok"] = "ok"
    group_key: str
    processed_alerts: int = Field(ge=0)
    firing_ingested: int = Field(ge=0)
    incidents_created: int = Field(ge=0)
    incidents_resolved: int = Field(ge=0)
    incident_ids: list[UUID] = Field(default_factory=list)


def _external_alert_fingerprint(alert: AlertmanagerAlert, service: str, alertname: str) -> str:
    """Derive stable SHA-256 external fingerprint from Alertmanager fingerprint + labels."""
    raw = f"alertmanager|{alert.fingerprint.strip()}|{service.lower()}|{alertname.lower()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _extract_alert_fields(alert: AlertmanagerAlert, group_key: str) -> dict[str, Any]:
    """Normalize Alertmanager labels and annotations into structured LogEventIn fields."""
    labels = alert.labels
    annotations = alert.annotations

    service = (
        labels.get("service")
        or labels.get("app")
        or labels.get("job")
        or "unknown-service"
    ).strip() or "unknown-service"
    environment = (labels.get("environment") or labels.get("env") or "production").strip()
    alertname = (labels.get("alertname") or "AlertmanagerAlert").strip() or "AlertmanagerAlert"
    sev_label = (labels.get("severity") or "").strip().lower()
    level: Literal["ERROR", "FATAL"] = (
        "FATAL" if sev_label in {"critical", "fatal", "page", "sev1"} else "ERROR"
    )
    summary = (
        annotations.get("description")
        or annotations.get("summary")
        or f"Alertmanager alert {alertname} firing for {service}"
    ).strip()
    ext_fp = _external_alert_fingerprint(alert, service, alertname)
    safe_trace = f"am-{alert.fingerprint[:48]}"

    log_event = LogEventIn(
        occurred_at=alert.startsAt,
        service=service[:128],
        environment=environment[:64],
        level=level,
        trace_id=safe_trace,
        request_id=None,
        error_type=alertname[:256],
        message=summary[:16384],
        stack_trace=None,
        attributes={
            "source": "alertmanager_v4",
            "group_key": group_key[:256],
            "alertmanager_fingerprint": alert.fingerprint[:128],
            "labels": dict(list(labels.items())[:32]),
            "annotations": dict(list(annotations.items())[:16]),
        },
    )
    return {
        "service": service,
        "alertname": alertname,
        "ext_fp": ext_fp,
        "log_event": log_event,
    }


def _validate_webhook_secret(settings: Settings, provided_secret: str | None) -> None:
    """Enforce X-Webhook-Secret with constant-time compare when WEBHOOK_SECRET is set."""
    configured = settings.webhook_secret.get_secret_value().strip()
    if not configured:
        return
    if not provided_secret or not hmac.compare_digest(provided_secret.strip(), configured):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Webhook-Secret header.",
        )


@router.post(
    "/webhooks/alertmanager",
    response_model=AlertmanagerWebhookResponse,
    status_code=status.HTTP_200_OK,
    responses={
        401: {"description": "Missing or invalid X-Webhook-Secret when configured."},
        503: {"description": "Database or Redis queue temporarily unavailable."},
    },
)
async def receive_alertmanager_webhook(
    payload: AlertmanagerWebhookPayload,
    request: Request,
    pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    redis_client: Annotated[RedisQueueClient, Depends(get_redis_client)],
    x_webhook_secret: Annotated[str | None, Header(alias="X-Webhook-Secret")] = None,
) -> AlertmanagerWebhookResponse:
    """Ingest Alertmanager v4 firing alerts and resolve matching active incidents."""
    settings: Settings = request.app.state.settings
    _validate_webhook_secret(settings, x_webhook_secret)

    firing_to_ingest: list[tuple[LogEventIn, str]] = []
    seen_incident_ids: dict[UUID, None] = {}
    incidents_created = 0
    incidents_resolved = 0
    firing_ingested = 0

    for alert in payload.alerts:
        parsed = _extract_alert_fields(alert, payload.groupKey)
        log_event: LogEventIn = parsed["log_event"]
        ext_fp: str = parsed["ext_fp"]

        if alert.status == "resolved":
            internal_fp = compute_fingerprint(
                service=log_event.service,
                environment=log_event.environment,
                error_type=log_event.error_type,
                message=log_event.message,
                stack_trace=log_event.stack_trace,
            )
            async with pool.acquire(timeout=5.0) as conn, conn.transaction():
                resolved_rows = await conn.fetch(
                    RESOLVE_BY_EXT_OR_FP_SQL,
                    ext_fp,
                    internal_fp,
                )
            for row in resolved_rows:
                incidents_resolved += 1
                seen_incident_ids[row["id"]] = None
            continue

        # Check if duplicate Alertmanager firing retry matches an already active/acknowledged
        # incident under its Alertmanager external_fingerprint.
        async with pool.acquire(timeout=5.0) as conn:
            existing = await conn.fetchrow(FIND_ACTIVE_BY_EXT_FP_SQL, ext_fp)

        if existing is not None and existing["status"] == "acknowledged":
            async with pool.acquire(timeout=5.0) as conn, conn.transaction():
                await conn.execute(
                    BUMP_ACKNOWLEDGED_INCIDENT_SQL,
                    existing["id"],
                    log_event.occurred_at,
                )
                await conn.execute(
                    INSERT_ACKNOWLEDGED_ALERT_LOG_SQL,
                    existing["id"],
                    existing["fingerprint"],
                    log_event.service,
                    log_event.environment,
                    log_event.level,
                    log_event.trace_id,
                    log_event.request_id,
                    log_event.message,
                    log_event.error_type,
                    log_event.stack_trace,
                    json.dumps(log_event.attributes, allow_nan=False),
                    log_event.occurred_at,
                )
            firing_ingested += 1
            seen_incident_ids[existing["id"]] = None
        else:
            firing_to_ingest.append((log_event, ext_fp))

    if firing_to_ingest:
        ingest_logs = [item[0] for item in firing_to_ingest]
        ingest_result = await ingest_log_batch(
            ingest_logs,
            pool=pool,
            redis_client=redis_client,
        )
        firing_ingested += ingest_result.ingested_events
        incidents_created += ingest_result.incidents_created

        ext_fp_by_service_fp: dict[str, str] = {}
        for log_ev, ext_fp in firing_to_ingest:
            internal_fp = compute_fingerprint(
                service=log_ev.service,
                environment=log_ev.environment,
                error_type=log_ev.error_type,
                message=log_ev.message,
                stack_trace=log_ev.stack_trace,
            )
            ext_fp_by_service_fp[internal_fp] = ext_fp

        async with pool.acquire(timeout=5.0) as conn, conn.transaction():
            for summary in ingest_result.incidents:
                seen_incident_ids[summary.incident_id] = None
                ext_fp_val = ext_fp_by_service_fp.get(summary.fingerprint)
                if ext_fp_val is not None:
                    await conn.execute(
                        SET_EXTERNAL_FINGERPRINT_SQL,
                        summary.incident_id,
                        ext_fp_val,
                    )

    return AlertmanagerWebhookResponse(
        group_key=payload.groupKey,
        processed_alerts=len(payload.alerts),
        firing_ingested=firing_ingested,
        incidents_created=incidents_created,
        incidents_resolved=incidents_resolved,
        incident_ids=list(seen_incident_ids.keys()),
    )
