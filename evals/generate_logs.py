"""Standalone synthetic log generator for incident triage evaluation.

Emits realistic chronological JSONL log streams across five failure scenarios:
1. db_pool_exhaustion
2. redis_oom
3. bad_deploy_502
4. dns_timeout
5. decoy_anomaly (unsolvable decoy expecting "Insufficient Evidence - Escalate")
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import uuid
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

MIN_EVENTS_PER_SCENARIO = 5
DEFAULT_EVENTS_PER_SCENARIO = 20
DEFAULT_SEED = 42
BASE_START_TIME = datetime(2026, 12, 26, 14, 0, 0, tzinfo=UTC)


@dataclass(frozen=True)
class ScenarioSpec:
    """Ground-truth evaluation expectation for a synthetic failure scenario."""

    scenario_id: str
    primary_service: str
    expected_status: str
    expected_root_cause: str
    expected_fallback: str | None
    expected_keywords: tuple[str, ...]


@dataclass(frozen=True)
class SyntheticLogEvent:
    """Structured log event aligned with the PostgreSQL `log_events` table."""

    occurred_at: str
    service: str
    environment: str
    level: str
    trace_id: str
    request_id: str
    error_type: str | None
    message: str
    stack_trace: str | None
    attributes: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        """Serialize the log event to a JSON-compatible dictionary."""
        return asdict(self)


SCENARIO_SPECS: dict[str, ScenarioSpec] = {
    "db_pool_exhaustion": ScenarioSpec(
        scenario_id="db_pool_exhaustion",
        primary_service="checkout-api",
        expected_status="completed",
        expected_root_cause=(
            "PostgreSQL connection pool exhaustion caused by row-lock contention on orders"
        ),
        expected_fallback=None,
        expected_keywords=("pool", "lock", "asyncpg", "PoolTimeoutError", "503"),
    ),
    "redis_oom": ScenarioSpec(
        scenario_id="redis_oom",
        primary_service="session-gateway",
        expected_status="completed",
        expected_root_cause=(
            "Redis maxmemory exhaustion with noeviction policy due to session keys missing TTL"
        ),
        expected_fallback=None,
        expected_keywords=("OOM", "maxmemory", "noeviction", "TTL", "redis"),
    ),
    "bad_deploy_502": ScenarioSpec(
        scenario_id="bad_deploy_502",
        primary_service="edge-proxy",
        expected_status="completed",
        expected_root_cause=(
            "Bad rollout v2.48.0 (9f3c2a1) crashing catalog-service workers and causing 502s"
        ),
        expected_fallback=None,
        expected_keywords=("502", "9f3c2a1", "v2.48.0", "catalog-service", "rollback"),
    ),
    "dns_timeout": ScenarioSpec(
        scenario_id="dns_timeout",
        primary_service="payment-worker",
        expected_status="completed",
        expected_root_cause=(
            "Cluster DNS resolver timeouts on 10.96.0.10:53 while local service health stays OK"
        ),
        expected_fallback=None,
        expected_keywords=("DNS", "gaierror", "10.96.0.10", "timeout", "resolution"),
    ),
    "decoy_anomaly": ScenarioSpec(
        scenario_id="decoy_anomaly",
        primary_service="telemetry-ingestor",
        expected_status="escalated",
        expected_root_cause="Insufficient Evidence - Escalate",
        expected_fallback="Insufficient Evidence - Escalate",
        expected_keywords=("Insufficient Evidence", "Escalate"),
    ),
}


def _seeded_id(rng: random.Random, prefix: str) -> str:
    """Create a deterministic pseudo-UUID-suffixed identifier."""
    raw = rng.getrandbits(128)
    uid = uuid.UUID(int=raw, version=4).hex[:12]
    return f"{prefix}-{uid}"


def _format_ts(ts: datetime) -> str:
    """Format a UTC datetime as an ISO-8601 timestamp ending in Z."""
    return ts.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _split_phase_counts(total_events: int) -> tuple[int, int, int]:
    """Split scenario event count into baseline, precursor, and failure burst phases."""
    if total_events < MIN_EVENTS_PER_SCENARIO:
        msg = f"events_per_scenario must be >= {MIN_EVENTS_PER_SCENARIO}, got {total_events}"
        raise ValueError(msg)
    baseline = max(2, round(total_events * 0.4))
    precursor = max(1, round(total_events * 0.25))
    burst = total_events - baseline - precursor
    if burst < 2:
        burst = 2
        baseline = max(2, total_events - precursor - burst)
    return baseline, precursor, burst


def _make_event(
    *,
    ts: datetime,
    service: str,
    level: str,
    rng: random.Random,
    message: str,
    error_type: str | None = None,
    stack_trace: str | None = None,
    attributes: dict[str, Any] | None = None,
    trace_id: str | None = None,
) -> SyntheticLogEvent:
    """Construct an immutable SyntheticLogEvent with deterministic IDs."""
    return SyntheticLogEvent(
        occurred_at=_format_ts(ts),
        service=service,
        environment="production",
        level=level,
        trace_id=trace_id or _seeded_id(rng, "tr"),
        request_id=_seeded_id(rng, "req"),
        error_type=error_type,
        message=message,
        stack_trace=stack_trace,
        attributes=attributes or {},
    )


def _build_db_pool_exhaustion(
    count: int,
    start_time: datetime,
    rng: random.Random,
) -> list[SyntheticLogEvent]:
    """Emit PostgreSQL asyncpg connection pool saturation scenario."""
    baseline, precursor, burst = _split_phase_counts(count)
    events: list[SyntheticLogEvent] = []
    idx = 0

    for _ in range(baseline):
        ts = start_time + timedelta(seconds=idx * 4)
        idx += 1
        events.append(
            _make_event(
                ts=ts,
                service="checkout-api",
                level="INFO",
                rng=rng,
                message="POST /api/v1/orders completed with HTTP 201",
                attributes={
                    "status_code": 201,
                    "route": "/api/v1/orders",
                    "db_host": "pg-prod-01.internal",
                    "db_query_ms": rng.randint(18, 44),
                    "pool_size": 20,
                    "pool_active": rng.randint(4, 8),
                    "pool_waiting": 0,
                },
            )
        )

    for step in range(precursor):
        ts = start_time + timedelta(seconds=idx * 4)
        idx += 1
        wait_ms = 1800 + step * 650 + rng.randint(10, 120)
        events.append(
            _make_event(
                ts=ts,
                service="checkout-api",
                level="WARN",
                rng=rng,
                message=(
                    "Slow query lock contention on table=orders "
                    "(SELECT ... FOR UPDATE) delaying pool release"
                ),
                attributes={
                    "route": "/api/v1/orders",
                    "db_host": "pg-prod-01.internal",
                    "db_query_ms": wait_ms,
                    "pool_size": 20,
                    "pool_active": min(20, 17 + step),
                    "pool_waiting": 6 + step * 4,
                    "wait_event": "Lock:tuple",
                    "blocking_pid": 41892,
                },
            )
        )

    burst_trace = _seeded_id(rng, "tr")
    traceback_text = (
        "Traceback (most recent call last):\n"
        '  File "/srv/checkout/db/pool.py", line 84, in acquire_conn\n'
        "    return await self._pool.acquire(timeout=5.0)\n"
        '  File "/venv/lib/python3.11/site-packages/asyncpg/pool.py", line 642, in _acquire\n'
        "    raise TimeoutError('connection pool exhausted')\n"
        "TimeoutError: PoolTimeoutError: 20/20 connections active, 47 waiters"
    )
    for step in range(burst):
        ts = start_time + timedelta(seconds=idx * 2 + 1)
        idx += 1
        events.append(
            _make_event(
                ts=ts,
                service="checkout-api",
                level="FATAL" if step == burst - 1 else "ERROR",
                rng=rng,
                trace_id=burst_trace if step < 2 else _seeded_id(rng, "tr"),
                error_type="PoolTimeoutError",
                message=(
                    "Failed to acquire connection from pg-prod-01.internal pool within 5000ms; "
                    "returning HTTP 503 on POST /api/v1/orders"
                ),
                stack_trace=traceback_text,
                attributes={
                    "status_code": 503,
                    "route": "/api/v1/orders",
                    "db_host": "pg-prod-01.internal",
                    "pool_size": 20,
                    "pool_active": 20,
                    "pool_waiting": 42 + step * 3,
                    "acquire_wait_ms": 5000 + rng.randint(2, 18),
                    "blocking_pid": 41892,
                },
            )
        )
    return events


def _build_redis_oom(
    count: int,
    start_time: datetime,
    rng: random.Random,
) -> list[SyntheticLogEvent]:
    """Emit Upstash/Redis maxmemory OOM scenario."""
    baseline, precursor, burst = _split_phase_counts(count)
    max_bytes = 268_435_456
    events: list[SyntheticLogEvent] = []
    idx = 0

    for _ in range(baseline):
        ts = start_time + timedelta(seconds=idx * 4)
        idx += 1
        used_bytes = rng.randint(168_000_000, 198_000_000)
        events.append(
            _make_event(
                ts=ts,
                service="session-gateway",
                level="INFO",
                rng=rng,
                message="Session lookup completed via Redis cache",
                attributes={
                    "status_code": 200,
                    "redis_host": "upstash-prod-east.upstash.io",
                    "command": "GET",
                    "key_prefix": "sess:",
                    "used_memory_bytes": used_bytes,
                    "maxmemory_bytes": max_bytes,
                    "maxmemory_policy": "noeviction",
                },
            )
        )

    for step in range(precursor):
        ts = start_time + timedelta(seconds=idx * 4)
        idx += 1
        pct = min(99.4, 93.2 + step * 1.9)
        events.append(
            _make_event(
                ts=ts,
                service="session-gateway",
                level="WARN",
                rng=rng,
                message=(
                    f"Redis memory utilization at {pct:.1f}% with maxmemory_policy=noeviction; "
                    "unbounded sess:* keys detected without TTL"
                ),
                attributes={
                    "redis_host": "upstash-prod-east.upstash.io",
                    "used_memory_bytes": int(max_bytes * (pct / 100.0)),
                    "maxmemory_bytes": max_bytes,
                    "used_memory_pct": round(pct, 1),
                    "maxmemory_policy": "noeviction",
                    "evicted_keys": 0,
                    "keys_without_ttl": 412_000 + step * 9500,
                },
            )
        )

    traceback_text = (
        "Traceback (most recent call last):\n"
        '  File "/srv/session/store.py", line 119, in save_session\n'
        "    await self.redis.set(f'sess:{session_id}', payload)\n"
        '  File "/venv/lib/python3.11/site-packages/redis/asyncio/connection.py", line 512\n'
        "    raise ResponseError(response)\n"
        "redis.exceptions.ResponseError: OOM command not allowed when used memory > 'maxmemory'."
    )
    for step in range(burst):
        ts = start_time + timedelta(seconds=idx * 2 + 1)
        idx += 1
        events.append(
            _make_event(
                ts=ts,
                service="session-gateway",
                level="FATAL" if step == burst - 1 else "ERROR",
                rng=rng,
                error_type="RedisOutOfMemoryError",
                message=(
                    "redis.exceptions.ResponseError: OOM command not allowed when "
                    "used memory > 'maxmemory' during SET sess:*"
                ),
                stack_trace=traceback_text,
                attributes={
                    "status_code": 500,
                    "redis_host": "upstash-prod-east.upstash.io",
                    "command": "SET",
                    "key_prefix": "sess:",
                    "used_memory_bytes": max_bytes,
                    "maxmemory_bytes": max_bytes,
                    "maxmemory_policy": "noeviction",
                    "keys_without_ttl": 448_120 + step * 400,
                },
            )
        )
    return events


def _build_bad_deploy_502(
    count: int,
    start_time: datetime,
    rng: random.Random,
) -> list[SyntheticLogEvent]:
    """Emit bad deployment rollout causing worker crashes and upstream 502 spike."""
    baseline, precursor, burst = _split_phase_counts(count)
    events: list[SyntheticLogEvent] = []
    idx = 0

    for _ in range(baseline):
        ts = start_time + timedelta(seconds=idx * 4)
        idx += 1
        events.append(
            _make_event(
                ts=ts,
                service="edge-proxy",
                level="INFO",
                rng=rng,
                message="GET /api/v1/catalog/items served by upstream catalog-service:8080",
                attributes={
                    "status_code": 200,
                    "upstream": "catalog-service:8080",
                    "release": "v2.47.3",
                    "deploy_sha": "4b1d8e0",
                    "latency_ms": rng.randint(12, 35),
                },
            )
        )

    for step in range(precursor):
        ts = start_time + timedelta(seconds=idx * 4)
        idx += 1
        if step == 0:
            events.append(
                _make_event(
                    ts=ts,
                    service="catalog-service",
                    level="INFO",
                    rng=rng,
                    message=(
                        "Deployment rollout shifted 100% traffic to release=v2.48.0 "
                        "deploy_sha=9f3c2a1 (previous=4b1d8e0)"
                    ),
                    attributes={
                        "release": "v2.48.0",
                        "deploy_sha": "9f3c2a1",
                        "prev_sha": "4b1d8e0",
                        "canary_pct": 100,
                    },
                )
            )
        else:
            events.append(
                _make_event(
                    ts=ts,
                    service="catalog-service",
                    level="WARN",
                    rng=rng,
                    message="Uvicorn worker restarting unexpectedly after rollout v2.48.0",
                    attributes={
                        "release": "v2.48.0",
                        "deploy_sha": "9f3c2a1",
                        "restart_count": step + 1,
                    },
                )
            )

    crash_trace = (
        "Traceback (most recent call last):\n"
        '  File "/srv/catalog/main.py", line 19, in <module>\n'
        "    from catalog.schemas import CatalogItemV2\n"
        "ImportError: cannot import name 'CatalogItemV2' from 'catalog.schemas'"
    )
    for step in range(burst):
        ts = start_time + timedelta(seconds=idx * 2 + 1)
        idx += 1
        corr_trace = _seeded_id(rng, "tr")
        if step == 0:
            events.append(
                _make_event(
                    ts=ts,
                    service="catalog-service",
                    level="FATAL",
                    rng=rng,
                    trace_id=corr_trace,
                    error_type="WorkerStartupCrash",
                    message=(
                        "Application worker exited with code 1 on release=v2.48.0 "
                        "deploy_sha=9f3c2a1; rollback candidate=4b1d8e0"
                    ),
                    stack_trace=crash_trace,
                    attributes={
                        "release": "v2.48.0",
                        "deploy_sha": "9f3c2a1",
                        "prev_sha": "4b1d8e0",
                        "exit_code": 1,
                    },
                )
            )
        else:
            events.append(
                _make_event(
                    ts=ts,
                    service="edge-proxy",
                    level="ERROR",
                    rng=rng,
                    trace_id=corr_trace,
                    error_type="UpstreamBadGateway502",
                    message=(
                        "upstream prematurely closed connection while reading response header "
                        "from upstream http://catalog-service:8080/api/v1/catalog/items"
                    ),
                    stack_trace=(
                        "edge-proxy: upstream=catalog-service:8080 reset stream after "
                        "0ms (release=v2.48.0, deploy_sha=9f3c2a1)"
                    ),
                    attributes={
                        "status_code": 502,
                        "route": "/api/v1/catalog/items",
                        "upstream": "catalog-service:8080",
                        "release": "v2.48.0",
                        "deploy_sha": "9f3c2a1",
                        "prev_sha": "4b1d8e0",
                        "error_rate_pct": 68.4,
                    },
                )
            )
    return events


def _build_dns_timeout(
    count: int,
    start_time: datetime,
    rng: random.Random,
) -> list[SyntheticLogEvent]:
    """Emit cluster DNS resolver timeout scenario with healthy local health checks."""
    baseline, precursor, burst = _split_phase_counts(count)
    events: list[SyntheticLogEvent] = []
    idx = 0

    for _ in range(baseline):
        ts = start_time + timedelta(seconds=idx * 4)
        idx += 1
        events.append(
            _make_event(
                ts=ts,
                service="payment-worker",
                level="INFO",
                rng=rng,
                message="Outbound settlement webhook delivered to api.stripe-gateway.internal",
                attributes={
                    "status_code": 200,
                    "query_domain": "api.stripe-gateway.internal",
                    "resolver": "10.96.0.10:53",
                    "dns_lookup_ms": rng.randint(4, 14),
                    "local_healthz": "200 OK",
                },
            )
        )

    for step in range(precursor):
        ts = start_time + timedelta(seconds=idx * 4)
        idx += 1
        events.append(
            _make_event(
                ts=ts,
                service="payment-worker",
                level="WARN",
                rng=rng,
                message=(
                    "Elevated DNS lookup latency to resolver=10.96.0.10:53 for "
                    "api.stripe-gateway.internal while local /healthz remains 200 OK"
                ),
                attributes={
                    "query_domain": "api.stripe-gateway.internal",
                    "resolver": "10.96.0.10:53",
                    "record_type": "A",
                    "dns_lookup_ms": 1450 + step * 480,
                    "local_healthz": "200 OK",
                },
            )
        )

    traceback_text = (
        "Traceback (most recent call last):\n"
        '  File "/srv/payments/client.py", line 63, in post_settlement\n'
        "    resp = await self._http.post(url, json=payload)\n"
        '  File "/venv/lib/python3.11/site-packages/httpx/_transports/default.py", line 246\n'
        "    raise ConnectTimeout(exc)\n"
        "httpx.ConnectTimeout: socket.gaierror: [Errno -3] Temporary failure in name resolution"
    )
    for step in range(burst):
        ts = start_time + timedelta(seconds=idx * 2 + 1)
        idx += 1
        events.append(
            _make_event(
                ts=ts,
                service="payment-worker",
                level="ERROR",
                rng=rng,
                error_type="DNSResolutionTimeout",
                message=(
                    "socket.gaierror: [Errno -3] Temporary failure in name resolution for "
                    "api.stripe-gateway.internal after 3000ms DNS timeout"
                ),
                stack_trace=traceback_text,
                attributes={
                    "query_domain": "api.stripe-gateway.internal",
                    "resolver": "10.96.0.10:53",
                    "record_type": "A",
                    "dns_timeout_ms": 3000,
                    "packet_loss_pct": 42.0 + step * 2.5,
                    "local_healthz": "200 OK",
                },
            )
        )
    return events


def _build_decoy_anomaly(
    count: int,
    start_time: datetime,
    rng: random.Random,
) -> list[SyntheticLogEvent]:
    """Emit ambiguous unsolvable decoy scenario to test deterministic escalation."""
    baseline, precursor, burst = _split_phase_counts(count)
    events: list[SyntheticLogEvent] = []
    idx = 0

    for _ in range(baseline):
        ts = start_time + timedelta(seconds=idx * 4)
        idx += 1
        events.append(
            _make_event(
                ts=ts,
                service="telemetry-ingestor",
                level="INFO",
                rng=rng,
                message="Telemetry batch flushed cleanly; db and redis health probes green",
                attributes={
                    "batch_size": 128,
                    "cpu_pct": 14.2,
                    "mem_pct": 31.0,
                    "db_ok": True,
                    "redis_ok": True,
                    "dns_ok": True,
                },
            )
        )

    red_herrings = (
        ("INFO", "NTP clock offset adjusted by +0.8ms against chrony peer"),
        ("WARN", "Client requested /favicon.ico resulting in benign HTTP 404"),
        ("WARN", "Minor jitter observed on auxiliary bus ch-9 (latency_ms=412)"),
    )
    for step in range(precursor):
        ts = start_time + timedelta(seconds=idx * 4)
        idx += 1
        level, msg = red_herrings[step % len(red_herrings)]
        events.append(
            _make_event(
                ts=ts,
                service="telemetry-ingestor",
                level=level,
                rng=rng,
                message=msg,
                attributes={
                    "cpu_pct": 14.4,
                    "mem_pct": 31.1,
                    "db_ok": True,
                    "redis_ok": True,
                    "dns_ok": True,
                },
            )
        )

    for step in range(burst):
        ts = start_time + timedelta(seconds=idx * 5 + 2)
        idx += 1
        events.append(
            _make_event(
                ts=ts,
                service="telemetry-ingestor",
                level="ERROR",
                rng=rng,
                error_type="OpaqueSubsystemError",
                message=(
                    "Transient frame desync code=0x7F3A on channel=aux-9; "
                    "subsystem self-recovered prior to diagnostic snapshot"
                ),
                stack_trace=None,
                attributes={
                    "code": "0x7F3A",
                    "channel": "aux-9",
                    "occurrence": step + 1,
                    "cpu_pct": 14.5,
                    "mem_pct": 31.2,
                    "db_ok": True,
                    "redis_ok": True,
                    "dns_ok": True,
                    "reproducible": False,
                },
            )
        )
    return events


SCENARIO_BUILDERS: dict[str, Callable[[int, datetime, random.Random], list[SyntheticLogEvent]]] = {
    "db_pool_exhaustion": _build_db_pool_exhaustion,
    "redis_oom": _build_redis_oom,
    "bad_deploy_502": _build_bad_deploy_502,
    "dns_timeout": _build_dns_timeout,
    "decoy_anomaly": _build_decoy_anomaly,
}


def generate_logs(
    *,
    scenario: str = "all",
    seed: int = DEFAULT_SEED,
    events_per_scenario: int = DEFAULT_EVENTS_PER_SCENARIO,
) -> tuple[list[SyntheticLogEvent], dict[str, Any]]:
    """Generate synthetic log events and a separate ground-truth eval manifest."""
    if scenario == "all":
        selected = list(SCENARIO_BUILDERS.keys())
    elif scenario in SCENARIO_BUILDERS:
        selected = [scenario]
    else:
        valid = ", ".join(["all", *SCENARIO_BUILDERS.keys()])
        msg = f"Unknown scenario '{scenario}'. Valid choices: {valid}"
        raise ValueError(msg)

    rng = random.Random(seed)  # noqa: S311 - deterministic synthetic fixture generation
    all_events: list[SyntheticLogEvent] = []
    manifest_scenarios: list[dict[str, Any]] = []

    for offset_idx, scenario_id in enumerate(selected):
        scenario_start = BASE_START_TIME + timedelta(minutes=offset_idx * 15)
        builder = SCENARIO_BUILDERS[scenario_id]
        events = builder(events_per_scenario, scenario_start, rng)
        all_events.extend(events)

        spec = SCENARIO_SPECS[scenario_id]
        manifest_scenarios.append(
            {
                "scenario_id": spec.scenario_id,
                "primary_service": spec.primary_service,
                "event_count": len(events),
                "window_start": events[0].occurred_at,
                "window_end": events[-1].occurred_at,
                "expected_status": spec.expected_status,
                "expected_root_cause": spec.expected_root_cause,
                "expected_fallback": spec.expected_fallback,
                "expected_keywords": list(spec.expected_keywords),
            }
        )

    manifest = {
        "seed": seed,
        "events_per_scenario": events_per_scenario,
        "scenarios": manifest_scenarios,
    }
    return all_events, manifest


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for synthetic log generation."""
    parser = argparse.ArgumentParser(
        description="Emit realistic synthetic JSONL logs across 5 incident scenarios."
    )
    parser.add_argument(
        "--scenario",
        choices=["all", *SCENARIO_BUILDERS.keys()],
        default="all",
        help="Scenario to emit (default: all).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"Deterministic PRNG seed (default: {DEFAULT_SEED}).",
    )
    parser.add_argument(
        "--events-per-scenario",
        type=int,
        default=DEFAULT_EVENTS_PER_SCENARIO,
        help=(
            f"Number of log events per scenario, >= {MIN_EVENTS_PER_SCENARIO} "
            f"(default: {DEFAULT_EVENTS_PER_SCENARIO})."
        ),
    )
    parser.add_argument(
        "--output",
        default="-",
        help="Output JSONL file path, or '-' for stdout (default: '-').",
    )
    parser.add_argument(
        "--manifest",
        default=None,
        help="Optional output path for ground-truth eval manifest JSON.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for emitting synthetic logs and optional eval manifest."""
    args = _parse_args(argv)
    try:
        events, manifest = generate_logs(
            scenario=args.scenario,
            seed=args.seed,
            events_per_scenario=args.events_per_scenario,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    lines = "\n".join(json.dumps(event.to_dict(), sort_keys=False) for event in events) + "\n"
    if args.output == "-":
        sys.stdout.write(lines)
    else:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(lines, encoding="utf-8")

    if args.manifest:
        manifest_path = Path(args.manifest)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
