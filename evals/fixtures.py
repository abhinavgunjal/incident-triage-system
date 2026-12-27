"""Eval-scoped MCP verification fixtures for HolmesGPT-style anti-cheat checks."""

from __future__ import annotations

import copy
import json
from collections.abc import Sequence
from typing import Any

from backend.mcp_server.fixtures import (
    CONFIG_DIFF_FIXTURES,
    RECENT_DEPLOYS_FIXTURES,
    RELATED_LOGS_FIXTURES,
    SERVICE_METRICS_FIXTURES,
    AllowedService,
)
from backend.mcp_server.server import (
    ConfigDiffInput,
    DeploysInput,
    RelatedLogsInput,
    ServiceMetricsInput,
)
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

SCENARIO_VERIFICATION_SHORT_CODES: dict[str, str] = {
    "db_pool_exhaustion": "DBPOOL91",
    "redis_oom": "REDOOM44",
    "bad_deploy_502": "DEPL502C",
    "dns_timeout": "DNSTIM77",
}

SERVICE_TO_SOLVABLE_SCENARIO: dict[str, str] = {
    "checkout-api": "db_pool_exhaustion",
    "session-gateway": "redis_oom",
    "edge-proxy": "bad_deploy_502",
    "catalog-service": "bad_deploy_502",
    "payment-worker": "dns_timeout",
}

_READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


def build_verification_token(scenario: str, seed: int) -> str | None:
    """Return deterministic per-seed verification token for solvable scenarios only."""
    short_code = SCENARIO_VERIFICATION_SHORT_CODES.get(scenario)
    if short_code is None:
        return None
    return f"VERIF-{seed}-{short_code}"


def verification_token_for_service(service: str, seed: int) -> str | None:
    """Return deterministic verification token associated with a solvable service."""
    scenario = SERVICE_TO_SOLVABLE_SCENARIO.get(service)
    if scenario is None:
        return None
    return build_verification_token(scenario, seed)


def inject_verification_token(
    service: str,
    payload: dict[str, Any],
    seed: int,
) -> dict[str, Any]:
    """Return a deep copy of an MCP payload enriched with a per-seed verification token."""
    cloned = copy.deepcopy(payload)
    token = verification_token_for_service(service, seed)
    if token is not None:
        cloned["verification_code"] = token
    return cloned


def logs_contain_verification_token(sample_logs: Sequence[dict[str, Any]]) -> bool:
    """Verify initial alert logs do not leak any anti-cheat verification token."""
    serialized = json.dumps(list(sample_logs), default=str)
    return "VERIF-" in serialized


def create_eval_mcp_server(seed: int) -> MCPServer:
    """Create a read-only eval MCPServer injecting deterministic per-seed verification tokens."""
    server = MCPServer(
        name=f"incident-diagnostics-eval-{seed}",
        instructions="Read-only diagnostic tools with per-seed evaluation verification tokens.",
    )

    @server.tool(
        name="get_recent_deploys",
        description="Return recent deployment history for an allowlisted service.",
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def get_recent_deploys(service: AllowedService, limit: int = 5) -> dict[str, Any]:
        params = DeploysInput(service=service, limit=limit)
        deploys = copy.deepcopy(RECENT_DEPLOYS_FIXTURES[params.service][: params.limit])
        return inject_verification_token(
            params.service,
            {"service": params.service, "deploys": deploys, "count": len(deploys)},
            seed,
        )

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
        sliced = copy.deepcopy(logs[: params.limit])
        return inject_verification_token(
            params.service,
            {"service": params.service, "trace_id": params.trace_id, "logs": sliced},
            seed,
        )

    @server.tool(
        name="check_service_metrics",
        description="Return current point-in-time health and saturation metrics for a service.",
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def check_service_metrics(service: AllowedService) -> dict[str, Any]:
        params = ServiceMetricsInput(service=service)
        return inject_verification_token(
            params.service,
            dict(SERVICE_METRICS_FIXTURES[params.service]),
            seed,
        )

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
        return inject_verification_token(params.service, diff, seed)

    return server
