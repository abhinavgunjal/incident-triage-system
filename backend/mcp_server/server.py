"""Read-only MCP diagnostic server built with the official `mcp` v2 SDK (MCPServer)."""

from __future__ import annotations

import contextvars
import json
import re
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from backend.mcp_server.fixtures import (
    CONFIG_DIFF_FIXTURES,
    RECENT_DEPLOYS_FIXTURES,
    RELATED_LOGS_FIXTURES,
    SERVICE_METRICS_FIXTURES,
    AllowedService,
)

_SAFE_TOKEN_RE = re.compile(r"^[a-zA-Z0-9._:-]{1,64}$")
MAX_MCP_RESPONSE_BYTES = 65536
_MCP_TRACEPARENT_VAR: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "mcp_traceparent",
    default=None,
)


def get_current_mcp_traceparent() -> str | None:
    """Return active W3C traceparent injected into in-process MCP tool context."""
    return _MCP_TRACEPARENT_VAR.get()

ALLOWED_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "get_recent_deploys",
        "query_related_logs",
        "check_service_metrics",
        "fetch_config_diff",
    }
)

_READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


def validate_optional_token(value: str | None, field_name: str) -> str | None:
    """Strictly validate optional trace_id or release tokens without coercing blanks."""
    if value is None:
        return None
    if len(value) > 128:
        msg = f"{field_name} exceeds maximum length."
        raise ValueError(msg)
    cleaned = value.strip()
    if not cleaned:
        msg = f"{field_name} must not be blank when provided."
        raise ValueError(msg)
    if not _SAFE_TOKEN_RE.fullmatch(cleaned):
        msg = f"Invalid {field_name}: must match ^[a-zA-Z0-9._:-]{{1,64}}$"
        raise ValueError(msg)
    return cleaned


class DeploysInput(BaseModel):
    """Validated input for get_recent_deploys."""

    model_config = ConfigDict(extra="forbid")

    service: AllowedService
    limit: StrictInt = Field(default=5, ge=1, le=50)


class RelatedLogsInput(BaseModel):
    """Validated input for query_related_logs."""

    model_config = ConfigDict(extra="forbid")

    service: AllowedService
    trace_id: str | None = Field(default=None, max_length=64)
    limit: StrictInt = Field(default=20, ge=1, le=50)

    @field_validator("trace_id")
    @classmethod
    def _check_trace_id(cls, value: str | None) -> str | None:
        return validate_optional_token(value, "trace_id")


class ServiceMetricsInput(BaseModel):
    """Validated input for check_service_metrics."""

    model_config = ConfigDict(extra="forbid")

    service: AllowedService


class ConfigDiffInput(BaseModel):
    """Validated input for fetch_config_diff."""

    model_config = ConfigDict(extra="forbid")

    service: AllowedService
    release: str | None = Field(default=None, max_length=64)

    @field_validator("release")
    @classmethod
    def _check_release(cls, value: str | None) -> str | None:
        return validate_optional_token(value, "release")


TOOL_INPUT_MODELS: dict[str, type[BaseModel]] = {
    "get_recent_deploys": DeploysInput,
    "query_related_logs": RelatedLogsInput,
    "check_service_metrics": ServiceMetricsInput,
    "fetch_config_diff": ConfigDiffInput,
}


def create_diagnostic_mcp_server() -> MCPServer:
    """Create and configure the read-only MCPServer instance with 4 diagnostic tools."""
    server = MCPServer(
        name="incident-diagnostics",
        instructions="Read-only diagnostic tools for incident triage.",
    )

    @server.tool(
        name="get_recent_deploys",
        description="Return recent deployment history for an allowlisted service.",
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def get_recent_deploys(service: AllowedService, limit: int = 5) -> dict[str, Any]:
        params = DeploysInput(service=service, limit=limit)
        deploys = RECENT_DEPLOYS_FIXTURES[params.service][: params.limit]
        return {"service": params.service, "deploys": deploys, "count": len(deploys)}

    @server.tool(
        name="query_related_logs",
        description=(
            "Query recent correlated log events for a service, optionally filtered by trace_id."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def query_related_logs(
        service: AllowedService,
        trace_id: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        params = RelatedLogsInput(service=service, trace_id=trace_id, limit=limit)
        logs = RELATED_LOGS_FIXTURES[params.service]
        if params.trace_id is not None:
            logs = [entry for entry in logs if entry.get("trace_id") == params.trace_id]
        sliced = logs[: params.limit]
        return {"service": params.service, "trace_id": params.trace_id, "logs": sliced}

    @server.tool(
        name="check_service_metrics",
        description="Return current point-in-time health and saturation metrics for a service.",
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def check_service_metrics(service: AllowedService) -> dict[str, Any]:
        params = ServiceMetricsInput(service=service)
        return dict(SERVICE_METRICS_FIXTURES[params.service])

    @server.tool(
        name="fetch_config_diff",
        description="Return redacted non-secret configuration changes for a service release.",
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def fetch_config_diff(
        service: AllowedService,
        release: str | None = None,
    ) -> dict[str, Any]:
        params = ConfigDiffInput(service=service, release=release)
        diff = dict(CONFIG_DIFF_FIXTURES[params.service])
        if params.release is not None and diff.get("release") != params.release:
            diff["requested_release"] = params.release
        return diff

    return server


mcp_server = create_diagnostic_mcp_server()


async def invoke_mcp_tool(
    server: MCPServer,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    traceparent: str | None = None,
) -> dict[str, Any]:
    """Validate tool name and arguments strictly, then invoke MCP tool in-process."""
    if tool_name not in ALLOWED_MCP_TOOLS:
        msg = f"Disallowed MCP tool '{tool_name}'."
        raise ValueError(msg)

    input_model = TOOL_INPUT_MODELS[tool_name]
    validated = input_model.model_validate(arguments)
    token = _MCP_TRACEPARENT_VAR.set(traceparent)
    try:
        result = await server.call_tool(tool_name, validated.model_dump())
    finally:
        _MCP_TRACEPARENT_VAR.reset(token)

    if not isinstance(result, CallToolResult):
        msg = f"Unexpected MCP tool result type for {tool_name}."
        raise RuntimeError(msg)
    if result.is_error:
        msg = f"MCP tool {tool_name} returned an error result."
        raise RuntimeError(msg)
    if result.structured_content is not None:
        payload = dict(result.structured_content)
        encoded = json.dumps(payload, default=str)
        if len(encoded.encode("utf-8")) > MAX_MCP_RESPONSE_BYTES:
            msg = f"MCP tool {tool_name} output exceeded size limit."
            raise RuntimeError(msg)
        return payload

    for block in result.content:
        text = getattr(block, "text", None)
        if isinstance(text, str) and text.strip():
            if len(text.encode("utf-8")) > MAX_MCP_RESPONSE_BYTES:
                msg = f"MCP tool {tool_name} output exceeded size limit."
                raise RuntimeError(msg)
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                msg = f"MCP tool {tool_name} returned non-JSON payload."
                raise RuntimeError(msg) from exc
            if isinstance(parsed, dict):
                return parsed
            return {"result": parsed}
    return {}


if __name__ == "__main__":
    mcp_server.run(transport="stdio")
