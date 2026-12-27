"""Pydantic v2 schemas for log ingestion, incident deduplication, and health checks."""

from __future__ import annotations

import json
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

LogLevel = Literal["DEBUG", "INFO", "WARN", "ERROR", "FATAL"]
IncidentSeverity = Literal["sev1", "sev2", "sev3", "sev4"]
IncidentStatus = Literal["open", "triaging", "acknowledged", "resolved", "escalated"]

MAX_ATTRIBUTE_KEYS = 64
MAX_ATTRIBUTES_BYTES = 16384


def _validate_clean_text(value: str, field_name: str) -> str:
    """Reject NUL bytes and whitespace-only strings incompatible with PG TEXT/tsvector."""
    if "\x00" in value:
        msg = f"{field_name} must not contain NUL bytes."
        raise ValueError(msg)
    stripped = value.strip()
    if not stripped:
        msg = f"{field_name} must not be blank."
        raise ValueError(msg)
    return stripped


class LogEventIn(BaseModel):
    """Single structured log record accepted by POST /api/v1/logs/ingest."""

    model_config = ConfigDict(extra="forbid")

    occurred_at: AwareDatetime
    service: str = Field(..., min_length=1, max_length=128)
    environment: str = Field(default="production", min_length=1, max_length=64)
    level: LogLevel
    trace_id: str | None = Field(default=None, max_length=128)
    request_id: str | None = Field(default=None, max_length=128)
    error_type: str | None = Field(default=None, max_length=256)
    message: str = Field(..., min_length=1, max_length=16384)
    stack_trace: str | None = Field(default=None, max_length=65536)
    attributes: dict[str, Any] = Field(default_factory=dict)

    @field_validator("service", "environment", "message")
    @classmethod
    def _validate_required_strings(cls, value: str, info: Any) -> str:
        return _validate_clean_text(value, str(info.field_name))

    @field_validator("trace_id", "request_id", "error_type", "stack_trace")
    @classmethod
    def _validate_optional_strings(cls, value: str | None, info: Any) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            msg = f"{info.field_name} must not contain NUL bytes."
            raise ValueError(msg)
        return value

    @field_validator("attributes")
    @classmethod
    def _validate_attributes(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > MAX_ATTRIBUTE_KEYS:
            msg = f"attributes cannot exceed {MAX_ATTRIBUTE_KEYS} keys."
            raise ValueError(msg)
        try:
            encoded = json.dumps(value, allow_nan=False)
        except (TypeError, ValueError) as exc:
            msg = f"attributes must be valid finite JSON: {exc}"
            raise ValueError(msg) from exc
        if "\x00" in encoded or "\\u0000" in encoded:
            msg = "attributes must not contain NUL bytes."
            raise ValueError(msg)
        if len(encoded.encode("utf-8")) > MAX_ATTRIBUTES_BYTES:
            msg = f"attributes JSON cannot exceed {MAX_ATTRIBUTES_BYTES} bytes."
            raise ValueError(msg)
        return value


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
    event_count: int = Field(ge=1)
    queued_for_triage: bool


class IngestLogsResponse(BaseModel):
    """Summary response for POST /api/v1/logs/ingest."""

    ingested_events: int = Field(ge=0)
    incidents_affected: int = Field(ge=0)
    incidents_created: int = Field(ge=0)
    incidents_queued: int = Field(ge=0)
    incidents: list[IngestedIncidentSummary]


class HealthResponse(BaseModel):
    """Health check response for GET /healthz."""

    status: Literal["ok", "degraded"]
    database: Literal["up", "down"]
    redis: Literal["up", "down"]
