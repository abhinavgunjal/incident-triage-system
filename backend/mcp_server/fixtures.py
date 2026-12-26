"""Seeded read-only telemetry fixtures backing the MCP diagnostic server."""

from __future__ import annotations

from typing import Any, Literal

AllowedService = Literal[
    "checkout-api",
    "session-gateway",
    "edge-proxy",
    "catalog-service",
    "payment-worker",
    "telemetry-ingestor",
]

ALLOWED_SERVICES: tuple[AllowedService, ...] = (
    "checkout-api",
    "session-gateway",
    "edge-proxy",
    "catalog-service",
    "payment-worker",
    "telemetry-ingestor",
)

RECENT_DEPLOYS_FIXTURES: dict[str, list[dict[str, Any]]] = {
    "checkout-api": [
        {
            "release": "v1.18.2",
            "deploy_sha": "7c2a91f",
            "prev_sha": "6a10be3",
            "deployed_at": "2026-12-24T09:15:00Z",
            "canary_pct": 100,
            "status": "healthy",
            "summary": "Routine dependency patch; no pool changes",
        },
        {
            "release": "v1.18.1",
            "deploy_sha": "6a10be3",
            "prev_sha": "5f09aa1",
            "deployed_at": "2026-12-20T16:40:00Z",
            "canary_pct": 100,
            "status": "healthy",
            "summary": "Added order idempotency index",
        },
    ],
    "session-gateway": [
        {
            "release": "v3.4.1",
            "deploy_sha": "8d41c20",
            "prev_sha": "2a9e011",
            "deployed_at": "2026-12-26T13:30:00Z",
            "canary_pct": 100,
            "status": "active",
            "summary": "Config reload adjusted session persistence flags",
        },
        {
            "release": "v3.4.0",
            "deploy_sha": "2a9e011",
            "prev_sha": "1c7f440",
            "deployed_at": "2026-12-22T11:00:00Z",
            "canary_pct": 100,
            "status": "healthy",
            "summary": "Upstash TLS client upgrade",
        },
    ],
    "catalog-service": [
        {
            "release": "v2.48.0",
            "deploy_sha": "9f3c2a1",
            "prev_sha": "4b1d8e0",
            "deployed_at": "2026-12-26T14:28:00Z",
            "canary_pct": 100,
            "status": "degraded",
            "summary": "100% rollout shifted; workers crashing with ImportError on CatalogItemV2",
        },
        {
            "release": "v2.47.3",
            "deploy_sha": "4b1d8e0",
            "prev_sha": "3e0b771",
            "deployed_at": "2026-12-23T18:10:00Z",
            "canary_pct": 100,
            "status": "healthy",
            "summary": "Last known healthy production release",
        },
    ],
    "edge-proxy": [
        {
            "release": "v4.11.0",
            "deploy_sha": "c19e82b",
            "prev_sha": "b02f119",
            "deployed_at": "2026-12-19T10:00:00Z",
            "canary_pct": 100,
            "status": "healthy",
            "summary": "Static upstream routing rules unchanged",
        }
    ],
    "payment-worker": [
        {
            "release": "v2.9.4",
            "deploy_sha": "e4410d2",
            "prev_sha": "d3309c1",
            "deployed_at": "2026-12-21T08:45:00Z",
            "canary_pct": 100,
            "status": "healthy",
            "summary": "Webhook retry jitter tuning",
        }
    ],
    "telemetry-ingestor": [
        {
            "release": "v1.6.2",
            "deploy_sha": "f1029a8",
            "prev_sha": "e0918b7",
            "deployed_at": "2026-12-17T12:00:00Z",
            "canary_pct": 100,
            "status": "healthy",
            "summary": "Stable batch telemetry collector",
        }
    ],
}

RELATED_LOGS_FIXTURES: dict[str, list[dict[str, Any]]] = {
    "checkout-api": [
        {
            "occurred_at": "2026-12-26T14:00:36Z",
            "level": "WARN",
            "trace_id": "tr-db-lock-001",
            "error_type": None,
            "message": "Slow query lock contention on table=orders (SELECT ... FOR UPDATE)",
            "attributes": {"db_query_ms": 3980, "wait_event": "Lock:tuple", "blocking_pid": 41892},
        },
        {
            "occurred_at": "2026-12-26T14:00:44Z",
            "level": "ERROR",
            "trace_id": "tr-db-pool-002",
            "error_type": "PoolTimeoutError",
            "message": "Failed to acquire connection from pg-prod-01.internal pool within 5000ms",
            "attributes": {
                "status_code": 503,
                "pool_size": 20,
                "pool_active": 20,
                "pool_waiting": 47,
            },
        },
    ],
    "session-gateway": [
        {
            "occurred_at": "2026-12-26T14:15:28Z",
            "level": "WARN",
            "trace_id": "tr-redis-warn-001",
            "error_type": None,
            "message": "Redis memory at 97.1% with maxmemory_policy=noeviction; sess:* lacks TTL",
            "attributes": {"used_memory_pct": 97.1, "keys_without_ttl": 431000},
        },
        {
            "occurred_at": "2026-12-26T14:15:40Z",
            "level": "ERROR",
            "trace_id": "tr-redis-oom-002",
            "error_type": "RedisOutOfMemoryError",
            "message": "OOM command not allowed when used memory > 'maxmemory' during SET sess:*",
            "attributes": {"used_memory_bytes": 268435456, "maxmemory_bytes": 268435456},
        },
    ],
    "edge-proxy": [
        {
            "occurred_at": "2026-12-26T14:30:40Z",
            "level": "ERROR",
            "trace_id": "tr-502-spike-001",
            "error_type": "UpstreamBadGateway502",
            "message": "upstream prematurely closed connection from http://catalog-service:8080",
            "attributes": {"status_code": 502, "deploy_sha": "9f3c2a1", "prev_sha": "4b1d8e0"},
        }
    ],
    "catalog-service": [
        {
            "occurred_at": "2026-12-26T14:30:38Z",
            "level": "FATAL",
            "trace_id": "tr-502-spike-001",
            "error_type": "WorkerStartupCrash",
            "message": (
                "ImportError: cannot import name 'CatalogItemV2' on release v2.48.0 (9f3c2a1)"
            ),
            "attributes": {"release": "v2.48.0", "deploy_sha": "9f3c2a1", "exit_code": 1},
        }
    ],
    "payment-worker": [
        {
            "occurred_at": "2026-12-26T14:45:40Z",
            "level": "ERROR",
            "trace_id": "tr-dns-timeout-001",
            "error_type": "DNSResolutionTimeout",
            "message": (
                "socket.gaierror: Temporary failure in name resolution for "
                "api.stripe-gateway.internal"
            ),
            "attributes": {
                "resolver": "10.96.0.10:53",
                "dns_timeout_ms": 3000,
                "local_healthz": "200 OK",
            },
        }
    ],
    "telemetry-ingestor": [
        {
            "occurred_at": "2026-12-26T15:00:35Z",
            "level": "INFO",
            "trace_id": "tr-decoy-ok-001",
            "error_type": None,
            "message": "Telemetry batch flushed cleanly; db and redis health probes green",
            "attributes": {"db_ok": True, "redis_ok": True, "dns_ok": True},
        },
        {
            "occurred_at": "2026-12-26T15:00:50Z",
            "level": "ERROR",
            "trace_id": "tr-decoy-err-002",
            "error_type": "OpaqueSubsystemError",
            "message": "Transient frame desync code=0x7F3A on channel=aux-9; self-recovered",
            "attributes": {"code": "0x7F3A", "channel": "aux-9", "reproducible": False},
        },
    ],
}

SERVICE_METRICS_FIXTURES: dict[str, dict[str, Any]] = {
    "checkout-api": {
        "service": "checkout-api",
        "window": "last_5m",
        "error_rate_pct": 34.2,
        "p95_latency_ms": 5012,
        "cpu_pct": 38.4,
        "mem_pct": 54.0,
        "local_healthz": "200 OK",
        "db_pool": {
            "host": "pg-prod-01.internal",
            "pool_size": 20,
            "pool_active": 20,
            "pool_waiting": 47,
            "db_lock_waiters": 12,
            "blocking_pid": 41892,
        },
    },
    "session-gateway": {
        "service": "session-gateway",
        "window": "last_5m",
        "error_rate_pct": 28.7,
        "p95_latency_ms": 94,
        "cpu_pct": 27.1,
        "mem_pct": 48.0,
        "local_healthz": "200 OK",
        "redis_memory": {
            "host": "upstash-prod-east.upstash.io",
            "used_memory_bytes": 268_435_456,
            "maxmemory_bytes": 268_435_456,
            "used_memory_pct": 100.0,
            "maxmemory_policy": "noeviction",
            "evicted_keys": 0,
            "keys_without_ttl": 448_120,
        },
    },
    "edge-proxy": {
        "service": "edge-proxy",
        "window": "last_5m",
        "error_rate_pct": 68.4,
        "status_502_pct": 68.4,
        "upstream": "catalog-service:8080",
        "p95_latency_ms": 14,
        "cpu_pct": 21.0,
        "mem_pct": 29.0,
        "local_healthz": "200 OK",
    },
    "catalog-service": {
        "service": "catalog-service",
        "window": "last_5m",
        "error_rate_pct": 100.0,
        "worker_restarts": 14,
        "active_release": "v2.48.0",
        "deploy_sha": "9f3c2a1",
        "p95_latency_ms": 0,
        "cpu_pct": 12.0,
        "mem_pct": 24.0,
        "local_healthz": "503 Unhealthy",
    },
    "payment-worker": {
        "service": "payment-worker",
        "window": "last_5m",
        "error_rate_pct": 41.5,
        "p95_latency_ms": 3015,
        "cpu_pct": 19.2,
        "mem_pct": 41.0,
        "local_healthz": "200 OK",
        "dns_resolver": {
            "resolver": "10.96.0.10:53",
            "dns_timeout_ms": 3000,
            "packet_loss_pct": 42.0,
        },
    },
    "telemetry-ingestor": {
        "service": "telemetry-ingestor",
        "window": "last_5m",
        "error_rate_pct": 0.02,
        "p95_latency_ms": 18,
        "cpu_pct": 14.5,
        "mem_pct": 31.2,
        "db_ok": True,
        "redis_ok": True,
        "dns_ok": True,
        "local_healthz": "200 OK",
    },
}

CONFIG_DIFF_FIXTURES: dict[str, dict[str, Any]] = {
    "checkout-api": {
        "service": "checkout-api",
        "release": "v1.18.2",
        "changed_keys": [],
        "diff_summary": "No config changes in last 7 days; DB_POOL_MAX_SIZE=20 unchanged.",
        "secret_values_redacted": True,
    },
    "session-gateway": {
        "service": "session-gateway",
        "release": "v3.4.1",
        "changed_keys": ["SESSION_TTL_SECONDS"],
        "diff_summary": (
            "SESSION_TTL_SECONDS changed from 3600 to 0 (no expiration) in v3.4.1; "
            "REDIS_MAXMEMORY_POLICY=noeviction."
        ),
        "secret_values_redacted": True,
    },
    "catalog-service": {
        "service": "catalog-service",
        "release": "v2.48.0",
        "changed_keys": ["IMAGE_TAG", "SCHEMA_MODULE"],
        "diff_summary": (
            "v2.47.3 (4b1d8e0) -> v2.48.0 (9f3c2a1): enabled CatalogItemV2 import in catalog.main."
        ),
        "secret_values_redacted": True,
    },
    "edge-proxy": {
        "service": "edge-proxy",
        "release": "v4.11.0",
        "changed_keys": [],
        "diff_summary": "No proxy routing config changes in last 7 days.",
        "secret_values_redacted": True,
    },
    "payment-worker": {
        "service": "payment-worker",
        "release": "v2.9.4",
        "changed_keys": [],
        "diff_summary": "No config changes; DNS_RESOLVER=10.96.0.10:53 unchanged.",
        "secret_values_redacted": True,
    },
    "telemetry-ingestor": {
        "service": "telemetry-ingestor",
        "release": "v1.6.2",
        "changed_keys": [],
        "diff_summary": "No config changes in last 14 days.",
        "secret_values_redacted": True,
    },
}
