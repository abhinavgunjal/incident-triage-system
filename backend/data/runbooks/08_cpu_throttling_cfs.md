# Runbook: Kubernetes CPU CFS Quota Throttling
Services: search-indexer, k8s-compute

## Symptoms
- Request `p95_latency_ms` jumps 5x-10x with zero explicit application error logs or dependency timeouts.
- Container cgroup telemetry reports high `cpu_throttled_periods_pct` (`nr_throttled`) despite low node-level average CPU.

## Root Cause
Bursty multi-threaded workloads hit tight Kubernetes CPU `limits` within short 100ms CFS quota windows, stalling event loops and GC pauses.

## Read-Only Diagnostic Steps
1. Compare container CPU throttling percentage against `p95_latency_ms` in service metrics.
2. Inspect recent manifest/config diffs for lowered CPU limits.

## Mitigation and Recovery
- Raise or remove CPU limits (keeping CPU `requests` accurate) or reduce worker thread concurrency.
- Confirm `p95_latency_ms` and throttled periods return to baseline.
