"""Pydantic v2 schemas for log ingestion, incident deduplication, and health checks."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

LogLevel = Literal["DEBUG", "INFO", "WARN", "ERROR", "FATAL"]
IncidentSeverity = Literal["sev1", "sev2", "sev3", "sev4"]
IncidentStatus = Literal["open", "triaging", "resolved", "escalated"]


class LogEventIn(BaseModel):
    """Single structured log record accepted by POST /api/v1/logs/ingest."""

    model_config = ConfigDict(extra="forbid")

    occurred_at: datetime
    service: str = Field(..., min_length=1, max_length=128)
    environment: str = Field(default="production", min_length=1, max_length=64)
    level: LogLevel
    trace_id: str | None = Field(default=None, max_length=128)
    request_id: str | None = Field(default=None, max_length=128)
    error_type: str | None = Field(default=None, max_length=256)
    message: str = Field(..., min_length=1, max_length=16384)
    stack_trace: str | None = Field(default=None, max_length=65536)
    attributes: dict[str, Any] = Field(default_factory=dict)


class IngestLogsRequest(BaseModel):
    """Bounded batch request payload for log ingestion."""

    model_config = ConfigDict(extra="forbid")

    logs: list[LogEventIn] = Field(..., min_length=1, max_length=500)


class IngestedIncidentSummary(BaseModel):
    """Per-incident deduplication and queuing result returned after ingestion."""

    incident_id: UUID
    fingerprint: str
    service: str
    severity: IncidentSeverity
    status: IncidentStatus
    is_new: bool
    event_count: int
    queued_for_triage: bool


class IngestLogsResponse(BaseModel):
    """Summary response for POST /api/v1/logs/ingest."""

    ingested_events: int
    incidents_affected: int
    incidents_created: int
    incidents_queued: int
    incidents: list[IngestedIncidentSummary]


class HealthResponse(BaseModel):
    """Health check response for GET /healthz."""

    status: Literal["ok", "degraded"]
    database: Literal["up", "down"]
    redis: Literal["up", "down"]
