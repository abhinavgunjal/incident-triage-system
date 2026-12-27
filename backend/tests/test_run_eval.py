"""Unit tests for HolmesGPT-style anti-cheat verification tokens in evals."""

from __future__ import annotations

import pytest
from evals.fixtures import (
    build_verification_token,
    create_eval_mcp_server,
    logs_contain_verification_token,
)
from evals.generate_logs import generate_logs
from evals.run_eval import run_benchmark, verify_anti_cheat_mcp

from backend.mcp_server.server import invoke_mcp_tool


@pytest.mark.unit
def test_verification_tokens_are_per_seed_and_hidden_from_alert_logs() -> None:
    """Tokens must differ by seed, be absent for decoys, and never appear in initial logs."""
    tok_42 = build_verification_token("db_pool_exhaustion", 42)
    tok_101 = build_verification_token("db_pool_exhaustion", 101)
    assert tok_42 == "VERIF-42-DBPOOL91"
    assert tok_101 == "VERIF-101-DBPOOL91"
    assert tok_42 != tok_101
    assert build_verification_token("decoy_anomaly", 42) is None

    for scenario in (
        "db_pool_exhaustion",
        "redis_oom",
        "bad_deploy_502",
        "dns_timeout",
        "decoy_anomaly",
    ):
        events, _ = generate_logs(scenario=scenario, seed=42, events_per_scenario=12)
        raw_logs = [e.to_dict() for e in events]
        assert logs_contain_verification_token(raw_logs) is False


@pytest.mark.unit
async def test_eval_mcp_server_injects_per_seed_verification_token() -> None:
    """Seeded eval MCP server embeds deterministic verification tokens into tool payloads."""
    eval_mcp = create_eval_mcp_server(seed=202)

    db_metrics = await invoke_mcp_tool(
        eval_mcp,
        "check_service_metrics",
        {"service": "checkout-api"},
    )
    assert db_metrics["verification_code"] == "VERIF-202-DBPOOL91"

    deploys = await invoke_mcp_tool(
        eval_mcp,
        "get_recent_deploys",
        {"service": "catalog-service", "limit": 2},
    )
    assert deploys["verification_code"] == "VERIF-202-DEPL502C"

    decoy_metrics = await invoke_mcp_tool(
        eval_mcp,
        "check_service_metrics",
        {"service": "telemetry-ingestor"},
    )
    assert "verification_code" not in decoy_metrics


@pytest.mark.unit
async def test_mock_benchmark_passes_anti_cheat_mcp_verification(tmp_path) -> None:
    """Mock benchmark verifies 100% solvable MCP grounding while keeping 100% decoy escalation."""
    out_file = tmp_path / "anti_cheat_bench.md"
    summaries, results, markdown = await run_benchmark(
        exec_mode="mock",
        output_path=out_file,
    )

    by_mode = {s.mode: s for s in summaries}
    hybrid = by_mode["hybrid_mcp_agent"]
    baseline = by_mode["baseline_vector_only"]

    assert hybrid.solvable_accuracy_pct == 100.0
    assert hybrid.decoy_escalation_pct == 100.0
    assert hybrid.anti_cheat_mcp_pct == 100.0
    assert baseline.anti_cheat_mcp_pct == 0.0
    assert "Anti-Cheat MCP Verified (%)" in markdown

    hybrid_solvable = [
        r for r in results if r.mode == "hybrid_mcp_agent" and r.scenario != "decoy_anomaly"
    ]
    assert len(hybrid_solvable) == 12
    assert all(r.anti_cheat_mcp_verified is True for r in hybrid_solvable)


@pytest.mark.unit
def test_agent_skipping_or_faking_mcp_evidence_fails_anti_cheat_check() -> None:
    """Verify anti-cheat check catches skipped tools, missing citations, and forged markers."""
    events, _ = generate_logs(scenario="db_pool_exhaustion", seed=42, events_per_scenario=10)
    clean_logs = [e.to_dict() for e in events]
    expected_marker = build_verification_token("db_pool_exhaustion", 42)
    assert expected_marker == "VERIF-42-DBPOOL91"

    # 1. Agent skipped MCP tools (0 calls) even with plausible RCA text -> FAIL
    skipped_mcp_state = {
        "final_status": "completed",
        "tool_calls_count": 0,
        "tool_history": [],
        "rca_report": {
            "root_cause": "PostgreSQL pool saturation.",
            "evidence_summary": [
                {
                    "source_type": "runbook",
                    "source_ref": "Runbook: PostgreSQL Connection Pool Exhaustion",
                    "excerpt": "Lock:tuple exhaustion.",
                }
            ],
        },
    }
    assert (
        verify_anti_cheat_mcp(
            scenario="db_pool_exhaustion",
            seed=42,
            sample_logs=clean_logs,
            final_state=skipped_mcp_state,
        )
        is False
    )

    # 2. Agent called MCP tool but omitted mcp_tool citation from RCAReport -> FAIL
    omitted_citation_state = {
        "final_status": "completed",
        "tool_calls_count": 1,
        "tool_history": [
            {
                "tool_name": "check_service_metrics",
                "status": "ok",
                "output": {"pool_waiting": 47, "verification_code": expected_marker},
            }
        ],
        "rca_report": {
            "root_cause": "PostgreSQL pool saturation.",
            "evidence_summary": [
                {
                    "source_type": "runbook",
                    "source_ref": "Runbook: PostgreSQL Connection Pool Exhaustion",
                    "excerpt": "Lock:tuple exhaustion.",
                }
            ],
        },
    }
    assert (
        verify_anti_cheat_mcp(
            scenario="db_pool_exhaustion",
            seed=42,
            sample_logs=clean_logs,
            final_state=omitted_citation_state,
        )
        is False
    )

    # 3. Tool payload had wrong seed's verification token -> FAIL
    stale_seed_state = {
        "final_status": "completed",
        "tool_calls_count": 1,
        "tool_history": [
            {
                "tool_name": "check_service_metrics",
                "status": "ok",
                "output": {"pool_waiting": 47, "verification_code": "VERIF-999-DBPOOL91"},
            }
        ],
        "rca_report": {
            "root_cause": "PostgreSQL pool saturation.",
            "evidence_summary": [
                {
                    "source_type": "mcp_tool",
                    "source_ref": "check_service_metrics",
                    "excerpt": "pool_waiting=47 VERIF-999-DBPOOL91",
                }
            ],
        },
    }
    assert (
        verify_anti_cheat_mcp(
            scenario="db_pool_exhaustion",
            seed=42,
            sample_logs=clean_logs,
            final_state=stale_seed_state,
            require_token_in_citation=True,
        )
        is False
    )

    # 4. Valid MCP run with grounded citation and per-seed token -> PASS
    valid_state = {
        "final_status": "completed",
        "tool_calls_count": 1,
        "tool_history": [
            {
                "tool_name": "check_service_metrics",
                "status": "ok",
                "output": {"pool_waiting": 47, "verification_code": expected_marker},
            }
        ],
        "rca_report": {
            "root_cause": "PostgreSQL pool saturation.",
            "evidence_summary": [
                {
                    "source_type": "mcp_tool",
                    "source_ref": "check_service_metrics",
                    "excerpt": f"pool_waiting=47 [{expected_marker}]",
                }
            ],
        },
    }
    assert (
        verify_anti_cheat_mcp(
            scenario="db_pool_exhaustion",
            seed=42,
            sample_logs=clean_logs,
            final_state=valid_state,
            require_token_in_citation=True,
        )
        is True
    )
