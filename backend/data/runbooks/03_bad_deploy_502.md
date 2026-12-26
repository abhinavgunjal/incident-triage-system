# Runbook: Bad Deployment Upstream 502 Spike
Services: edge-proxy, catalog-service

## Symptoms
- `edge-proxy` emits bursts of `UpstreamBadGateway502` (`upstream prematurely closed connection while reading response header`) on routes such as `/api/v1/catalog/items`.
- Correlated `catalog-service` logs show `WorkerStartupCrash` (`ImportError` or non-zero exit code) immediately after a rollout (`deploy_sha` / `release`).
- Error rate spikes sharply (`>50%`) right after traffic shifts to the new release.

## Root Cause
A broken application release (`deploy_sha`) fails worker startup or crashes per-request, causing upstream TCP resets and HTTP `502 Bad Gateway` responses at `edge-proxy`.

## Read-Only Diagnostic Steps
1. Check `get_recent_deploys` for `catalog-service` and `edge-proxy` to identify the latest rollout timestamp, `deploy_sha`, and `prev_sha`.
2. Inspect `query_related_logs` using the correlated `trace_id` to link proxy `502` errors to upstream `WorkerStartupCrash` / `ImportError` traces.
3. Compare `fetch_config_diff` on the new release for mismatched image tags or missing module/schema configuration.

## Mitigation and Recovery
- Immediately roll back `catalog-service` from the faulty release (for example `v2.48.0` / `9f3c2a1`) to the last known healthy SHA (`4b1d8e0`).
- Verify `edge-proxy` `502` error rate returns below `0.1%` before diagnosing the broken import in CI.
