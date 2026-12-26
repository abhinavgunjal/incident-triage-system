"""Unit tests for the standalone synthetic log generator."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from evals.generate_logs import SCENARIO_SPECS, generate_logs, main

REQUIRED_FIELDS = {
    "occurred_at",
    "service",
    "environment",
    "level",
    "trace_id",
    "request_id",
    "error_type",
    "message",
    "stack_trace",
    "attributes",
}


@pytest.mark.unit
def test_generate_all_scenarios_emits_chronological_valid_records() -> None:
    events, manifest = generate_logs(scenario="all", seed=42, events_per_scenario=12)

    assert len(events) == 5 * 12
    assert len(manifest["scenarios"]) == 5

    timestamps = [datetime.fromisoformat(e.occurred_at.replace("Z", "+00:00")) for e in events]
    assert all(timestamps[i] < timestamps[i + 1] for i in range(len(timestamps) - 1))

    for event in events:
        payload = event.to_dict()
        assert set(payload.keys()) == REQUIRED_FIELDS
        assert "expected_root_cause" not in payload
        assert "scenario_id" not in payload


@pytest.mark.unit
def test_generate_logs_is_deterministic_for_identical_seed() -> None:
    first_events, first_manifest = generate_logs(scenario="all", seed=99, events_per_scenario=10)
    second_events, second_manifest = generate_logs(scenario="all", seed=99, events_per_scenario=10)
    diff_events, _ = generate_logs(scenario="all", seed=100, events_per_scenario=10)

    assert first_events == second_events
    assert first_manifest == second_manifest
    assert first_events != diff_events


@pytest.mark.unit
@pytest.mark.parametrize(
    ("scenario", "expected_error_type"),
    [
        ("db_pool_exhaustion", "PoolTimeoutError"),
        ("redis_oom", "RedisOutOfMemoryError"),
        ("bad_deploy_502", "UpstreamBadGateway502"),
        ("dns_timeout", "DNSResolutionTimeout"),
        ("decoy_anomaly", "OpaqueSubsystemError"),
    ],
)
def test_each_scenario_contains_expected_failure_signature(
    scenario: str,
    expected_error_type: str,
) -> None:
    events, manifest = generate_logs(scenario=scenario, seed=42, events_per_scenario=12)
    error_types = {e.error_type for e in events if e.error_type is not None}

    assert expected_error_type in error_types
    assert len(manifest["scenarios"]) == 1


@pytest.mark.unit
def test_decoy_anomaly_has_no_stack_trace_and_expects_escalation() -> None:
    events, manifest = generate_logs(scenario="decoy_anomaly", seed=42, events_per_scenario=10)
    error_events = [e for e in events if e.level == "ERROR"]

    assert error_events
    assert all(e.stack_trace is None for e in error_events)
    assert all(e.attributes.get("db_ok") is True for e in events)
    assert all(e.attributes.get("redis_ok") is True for e in events)

    entry = manifest["scenarios"][0]
    assert entry["expected_status"] == "escalated"
    assert entry["expected_fallback"] == "Insufficient Evidence - Escalate"
    assert SCENARIO_SPECS["decoy_anomaly"].expected_fallback == "Insufficient Evidence - Escalate"


@pytest.mark.unit
def test_cli_writes_stdout_jsonl_and_optional_manifest(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manifest_path = tmp_path / "manifest.json"
    exit_code = main(
        [
            "--scenario",
            "redis_oom",
            "--events-per-scenario",
            "8",
            "--output",
            "-",
            "--manifest",
            str(manifest_path),
        ]
    )

    assert exit_code == 0
    captured = capsys.readouterr()
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert len(lines) == 8
    parsed_first = json.loads(lines[0])
    assert parsed_first["service"] == "session-gateway"

    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest_data["scenarios"][0]["scenario_id"] == "redis_oom"


@pytest.mark.unit
def test_cli_rejects_too_few_events(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = main(["--events-per-scenario", "2"])

    assert exit_code == 2
    assert "events_per_scenario must be >=" in capsys.readouterr().err
