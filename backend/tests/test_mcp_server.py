"""Unit tests for the read-only MCP diagnostic server and strict input validation."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

from backend.mcp_server.server import invoke_mcp_tool, mcp_server

MCP_DIR = Path(__file__).resolve().parents[1] / "mcp_server"


@pytest.mark.unit
async def test_mcp_server_registers_four_read_only_tools() -> None:
    tools = await mcp_server.list_tools()
    by_name = {tool.name: tool for tool in tools}

    assert set(by_name.keys()) == {
        "get_recent_deploys",
        "query_related_logs",
        "check_service_metrics",
        "fetch_config_diff",
    }
    for tool in tools:
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False


@pytest.mark.unit
async def test_mcp_tools_return_scenario_telemetry_and_benign_decoy() -> None:
    deploys = await invoke_mcp_tool(
        mcp_server,
        "get_recent_deploys",
        {"service": "catalog-service", "limit": 2},
    )
    assert deploys["count"] == 2
    assert deploys["deploys"][0]["deploy_sha"] == "9f3c2a1"

    logs = await invoke_mcp_tool(
        mcp_server,
        "query_related_logs",
        {"service": "edge-proxy", "trace_id": "tr-502-spike-001", "limit": 10},
    )
    assert len(logs["logs"]) == 1
    assert logs["logs"][0]["error_type"] == "UpstreamBadGateway502"

    metrics = await invoke_mcp_tool(
        mcp_server,
        "check_service_metrics",
        {"service": "checkout-api"},
    )
    assert metrics["db_pool"]["pool_waiting"] == 47

    diff = await invoke_mcp_tool(
        mcp_server,
        "fetch_config_diff",
        {"service": "session-gateway", "release": "v3.4.1"},
    )
    assert "SESSION_TTL_SECONDS" in diff["changed_keys"]

    decoy_metrics = await invoke_mcp_tool(
        mcp_server,
        "check_service_metrics",
        {"service": "telemetry-ingestor"},
    )
    assert decoy_metrics["db_ok"] is True
    assert decoy_metrics["redis_ok"] is True
    assert decoy_metrics["dns_ok"] is True
    assert decoy_metrics["error_rate_pct"] < 0.1


@pytest.mark.unit
async def test_mcp_tools_reject_unallowlisted_services_and_bad_tokens() -> None:
    with pytest.raises(ValidationError):
        await invoke_mcp_tool(mcp_server, "check_service_metrics", {"service": "unknown-svc"})

    with pytest.raises(ToolError):
        await mcp_server.call_tool("check_service_metrics", {"service": "unknown-svc"})

    with pytest.raises(ValueError):
        await invoke_mcp_tool(
            mcp_server,
            "get_recent_deploys",
            {"service": "checkout-api", "limit": 999},
        )

    with pytest.raises(ValueError):
        await invoke_mcp_tool(
            mcp_server,
            "get_recent_deploys",
            {"service": "checkout-api", "limit": True},
        )

    with pytest.raises(ValueError):
        await invoke_mcp_tool(
            mcp_server,
            "check_service_metrics",
            {"service": "checkout-api", "extra_field": "unexpected"},
        )

    with pytest.raises(ValueError):
        await invoke_mcp_tool(
            mcp_server,
            "query_related_logs",
            {"service": "checkout-api", "trace_id": "   "},
        )

    with pytest.raises(ValueError):
        await invoke_mcp_tool(
            mcp_server,
            "query_related_logs",
            {"service": "checkout-api", "trace_id": "tr-1; rm -rf /"},
        )

    with pytest.raises(ValueError, match="Disallowed MCP tool"):
        await invoke_mcp_tool(mcp_server, "run_shell", {"cmd": "whoami"})


@pytest.mark.unit
def test_mcp_server_contains_zero_shell_or_subprocess_calls() -> None:
    for py_file in MCP_DIR.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = {alias.name for alias in node.names}
                assert "subprocess" not in names
                assert "pty" not in names
            elif isinstance(node, ast.ImportFrom):
                assert node.module not in {"subprocess", "pty"}
            elif isinstance(node, ast.Attribute) and node.attr in {"system", "popen"}:
                raise AssertionError(f"Forbidden shell call {node.attr} in {py_file.name}")
