"""Pydantic v2 schemas for triage execution, timeline events, simulation, and incident details."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.models.incident import IncidentSeverity, IncidentStatus

HumanVerdict = Literal["confirmed", "overridden"]
LifecycleTargetStatus = Literal["acknowledged", "resolved", "open"]

TimelineStatus = Literal[
    "started",
    "completed",
    "skipped",
    "escalated",
    "timed_out",
    "failed",
]

TriageRunStatus = Literal[
    "queued",
    "running",
    "completed",
    "escalated",
    "failed",
    "timed_out",
]

ScenarioName = Literal[
    "db_pool_exhaustion",
    "redis_oom",
    "bad_deploy_502",
    "dns_timeout",
    "decoy_anomaly",
]


class TimelineEvent(BaseModel):
    """Structured node transition event persisted and streamed via SSE."""

    step: str = Field(min_length=1, max_length=64)
    status: TimelineStatus
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    detail: str = Field(min_length=1, max_length=512)
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvidenceCitation(BaseModel):
    """Grounded citation referencing an exact runbook title, MCP tool, or log event."""

    source_type: Literal["runbook", "mcp_tool", "log_event"]
    source_ref: str = Field(min_length=1, max_length=256)
    excerpt: str = Field(min_length=1, max_length=1000)


class TriageRunResponse(BaseModel):
    """Response model for POST /api/v1/incidents/{incident_id}/triage and run history."""

    triage_run_id: UUID
    incident_id: UUID
    fingerprint: str
    status: TriageRunStatus
    tool_calls_count: int = Field(ge=0, le=3)
    retrieval_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    root_cause: str | None = None
    evidence_summary: list[EvidenceCitation] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)
    timeline_events: list[TimelineEvent] = Field(default_factory=list)
    fallback_reason: str | None = None
    started_at: datetime
    completed_at: datetime | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    human_verdict: HumanVerdict | None = None
    verdict_note: str | None = None
    verdict_at: datetime | None = None
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    estimated_cost_usd: float | None = Field(default=None, ge=0.0)
    trace_id: str | None = None
    created_at: datetime


class IncidentDetailResponse(BaseModel):
    """Detailed incident view including the latest triage run and timeline."""

    id: UUID
    fingerprint: str
    title: str
    service: str
    environment: str
    severity: IncidentSeverity
    status: IncidentStatus
    first_seen_at: datetime
    last_seen_at: datetime
    acknowledged_at: datetime | None = None
    resolved_at: datetime | None = None
    external_fingerprint: str | None = None
    event_count: int = Field(ge=1)
    created_at: datetime
    updated_at: datetime
    latest_triage_run: TriageRunResponse | None = None
    timeline_events: list[TimelineEvent] = Field(default_factory=list)


class IncidentListItem(BaseModel):
    """Compact summary row returned by GET /api/v1/incidents."""

    id: UUID
    fingerprint: str
    title: str
    service: str
    environment: str
    severity: IncidentSeverity
    status: IncidentStatus
    event_count: int = Field(ge=1)
    first_seen_at: datetime
    last_seen_at: datetime
    acknowledged_at: datetime | None = None
    resolved_at: datetime | None = None
    created_at: datetime
    latest_triage_status: TriageRunStatus | None = None
    latest_root_cause: str | None = None
    latest_fallback_reason: str | None = None
    latest_tool_calls_count: int | None = Field(default=None, ge=0, le=3)
    latest_retrieval_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    human_verdict: HumanVerdict | None = None


class IncidentListResponse(BaseModel):
    """Paginated list of recent incidents for the dashboard."""

    count: int = Field(ge=0)
    incidents: list[IncidentListItem]


class SimulateScenarioResponse(BaseModel):
    """Response model for POST /api/v1/simulate/{scenario}."""

    incident_id: UUID
    scenario: ScenarioName
    event_count: int = Field(ge=1)
    incidents_affected: int = Field(ge=1)


class UpdateIncidentStatusRequest(BaseModel):
    """Request payload for PATCH /api/v1/incidents/{incident_id}/status."""

    model_config = ConfigDict(extra="forbid")

    status: LifecycleTargetStatus


class IncidentStatusUpdateResponse(BaseModel):
    """Response payload returned after transitioning incident lifecycle status."""

    id: UUID
    status: IncidentStatus
    acknowledged_at: datetime | None = None
    resolved_at: datetime | None = None
    updated_at: datetime


class IncidentVerdictRequest(BaseModel):
    """Request payload for POST /api/v1/incidents/{incident_id}/verdict."""

    model_config = ConfigDict(extra="forbid")

    verdict: HumanVerdict
    note: str | None = Field(default=None, max_length=1000)

    @field_validator("note")
    @classmethod
    def _clean_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            msg = "note must not contain NUL bytes."
            raise ValueError(msg)
        cleaned = value.strip()
        return cleaned or None


class TriageVerdictResponse(BaseModel):
    """Response payload confirming human review verdict recorded on latest triage run."""

    triage_run_id: UUID
    incident_id: UUID
    human_verdict: HumanVerdict
    verdict_note: str | None = None
    verdict_at: datetime


class ServiceAccuracyMetric(BaseModel):
    """Closed-loop human confirmation accuracy broken down by service."""

    service: str
    runs: int = Field(ge=0)
    confirmed: int = Field(ge=0)
    overridden: int = Field(ge=0)
    accuracy_pct: float | None = Field(default=None, ge=0.0, le=100.0)


class MetricsOverviewResponse(BaseModel):
    """Bounded operational, closed-loop verdict accuracy, and token cost overview."""

    total_incidents: int = Field(ge=0)
    total_runs: int = Field(ge=0)
    completed_runs: int = Field(ge=0)
    escalated_runs: int = Field(ge=0)
    timed_out_runs: int = Field(ge=0)
    median_latency_ms: float | None = Field(default=None, ge=0.0)
    p95_latency_ms: float | None = Field(default=None, ge=0.0)
    avg_mcp_tool_calls: float = Field(ge=0.0)
    verdicts_total: int = Field(ge=0)
    verdicts_confirmed: int = Field(ge=0)
    verdicts_overridden: int = Field(ge=0)
    confirmed_accuracy_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    total_input_tokens: int = Field(ge=0)
    total_output_tokens: int = Field(ge=0)
    avg_tokens_per_run: float = Field(ge=0.0)
    estimated_total_cost_usd: float = Field(ge=0.0)
    estimated_avg_cost_usd: float = Field(ge=0.0)
    by_service: list[ServiceAccuracyMetric] = Field(default_factory=list)
