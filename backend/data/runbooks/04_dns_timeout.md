# Runbook: Cluster DNS Resolution Timeout
Services: payment-worker, coredns, dns

## Symptoms
- Outbound HTTP workers log `DNSResolutionTimeout` (`socket.gaierror: [Errno -3] Temporary failure in name resolution` or `httpx.ConnectTimeout`) after `3000ms` when resolving internal hosts (e.g. `api.stripe-gateway.internal`).
- Preceded by `WARN` logs showing rising `dns_lookup_ms` toward resolver `10.96.0.10:53`.
- Local `/healthz` checks remain `200 OK`, proving the worker process itself is alive and not OOM/deadlocked.

## Root Cause
Cluster DNS resolver (`CoreDNS` / `10.96.0.10:53`) packet loss, conntrack table exhaustion, or upstream VPC DNS throttling prevents name resolution while intra-pod health endpoints remain healthy.

## Read-Only Diagnostic Steps
1. Confirm `local_healthz` is `200 OK` while `dns_timeout_ms` and `packet_loss_pct` are elevated in `check_service_metrics`.
2. Check recent deploys and config diffs to rule out bad service endpoints or proxy URL changes.
3. Inspect correlated logs to verify failures occur during `socket.getaddrinfo` before TCP connect.

## Mitigation and Recovery
- Inspect CoreDNS pod health, CPU saturation, and node `nf_conntrack` drop counters.
- Enable or verify `ndots` tuning and NodeLocal DNSCache to cut UDP DNS round trips.
- Confirm `dns_lookup_ms` returns under `20ms` and outbound webhook retries succeed.
