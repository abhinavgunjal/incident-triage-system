"""Typed state and strict Pydantic v2 schemas for the LangGraph triage workflow."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field, model_validator

from backend.app.models.triage import (
    EvidenceCitation,
    TimelineEvent,
    TimelineStatus,
    TriageRunStatus,
)
from backend.mcp_server.fixtures import AllowedService
from backend.mcp_server.server import (
    ConfigDiffInput,
    DeploysInput,
    RelatedLogsInput,
    ServiceMetricsInput,
)

__all__ = [
    "EvidenceCitation",
    "MCPToolChoice",
    "MCPToolName",
    "RCAReport",
    "SERVICE_DIAGNOSTIC_SCOPE",
    "TimelineEvent",
    "TimelineStatus",
    "ToolCallRecord",
    "TriageRunStatus",
    "TriageState",
    "build_validated_mcp_arguments",
]

MCPToolName = Literal[
    "get_recent_deploys",
    "query_related_logs",
    "check_service_metrics",
    "fetch_config_diff",
]

# Explicit cross-service diagnostic allowlist preventing prompt-injected pivoting
# to unrelated services (edge-proxy legitimately calls catalog-service).
SERVICE_DIAGNOSTIC_SCOPE: dict[str, frozenset[str]] = {
    "edge-proxy": frozenset({"edge-proxy", "catalog-service"}),
}


class ToolCallRecord(BaseModel):
    """Audit record of a single in-process MCP tool invocation."""

    call_index: int = Field(ge=1, le=3)
    tool_name: str = Field(min_length=1, max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict)
    output: dict[str, Any] = Field(default_factory=dict)
    latency_ms: int = Field(ge=0)
    status: Literal["ok", "validation_error", "timed_out"]


class RCAReport(BaseModel):
    """Structured root cause analysis emitted by Gemini and validated before persistence."""

    root_cause: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(ge=0.0, le=1.0)
    is_sufficient_evidence: bool
    evidence_summary: list[EvidenceCitation] = Field(default_factory=list, max_length=15)
    recommended_actions: list[str] = Field(default_factory=list, max_length=15)
    contradictions_or_gaps: list[str] = Field(default_factory=list, max_length=10)


class MCPToolChoice(BaseModel):
    """Gemini-compatible flat structured decision schema for MCP diagnostic steps.

    Uses explicit optional scalar fields instead of an unconstrained dict so
    Gemini `response_schema` compilation succeeds without additionalProperties errors.
    """

    action: Literal["call_tool", "finish"]
    tool_name: MCPToolName | None = None
    service: AllowedService | None = None
    limit: int | None = Field(default=None, ge=1, le=50)
    trace_id: str | None = Field(default=None, max_length=64)
    release: str | None = Field(default=None, max_length=64)
    rationale: str = Field(min_length=1, max_length=512)

    @model_validator(mode="after")
    def _validate_action_tool_pairing(self) -> MCPToolChoice:
        if self.action == "call_tool" and self.tool_name is None:
            msg = "tool_name is required when action == 'call_tool'."
            raise ValueError(msg)
        if self.action == "finish" and self.tool_name is not None:
            msg = "tool_name must be null when action == 'finish'."
            raise ValueError(msg)
        return self


def build_validated_mcp_arguments(
    choice: MCPToolChoice,
    *,
    default_service: str,
) -> tuple[MCPToolName, dict[str, Any]]:
    """Validate flat Gemini tool fields and service scope before invoking MCPServer."""
    if choice.tool_name is None:
        msg = "tool_name must be set when action == 'call_tool'."
        raise ValueError(msg)

    raw_service = choice.service or default_service
    allowed_targets = SERVICE_DIAGNOSTIC_SCOPE.get(default_service, frozenset({default_service}))
    if raw_service not in allowed_targets:
        msg = f"Service '{raw_service}' is outside diagnostic scope for '{default_service}'."
        raise ValueError(msg)

    tool_name = choice.tool_name

    if tool_name == "get_recent_deploys":
        validated = DeploysInput(
            service=raw_service,  # type: ignore[arg-type]
            limit=choice.limit if choice.limit is not None else 5,
        )
        return tool_name, validated.model_dump()

    if tool_name == "query_related_logs":
        validated_logs = RelatedLogsInput(
            service=raw_service,  # type: ignore[arg-type]
            trace_id=choice.trace_id,
            limit=choice.limit if choice.limit is not None else 20,
        )
        return tool_name, validated_logs.model_dump()

    if tool_name == "check_service_metrics":
        validated_metrics = ServiceMetricsInput(
            service=raw_service,  # type: ignore[arg-type]
        )
        return tool_name, validated_metrics.model_dump()

    validated_diff = ConfigDiffInput(
        service=raw_service,  # type: ignore[arg-type]
        release=choice.release,
    )
    return tool_name, validated_diff.model_dump()


class TriageState(TypedDict):
    """Mutable LangGraph state passed across triage nodes."""

    incident_id: str
    fingerprint: str
    service: str
    environment: str
    severity: str
    title: str
    sample_logs: list[dict[str, Any]]
    symptom_summary: str
    query_text: str
    retrieved_chunks: list[dict[str, Any]]
    retrieval_confidence: float
    tool_calls_count: int
    tool_history: list[dict[str, Any]]
    diagnosis_complete: bool
    rca_report: dict[str, Any] | None
    final_status: TriageRunStatus
    fallback_reason: str | None
    timeline_events: list[dict[str, Any]]
    error_detail: str | None
    trace_id: str | None
    input_tokens: int
    output_tokens: int
    budget_exceeded: bool
