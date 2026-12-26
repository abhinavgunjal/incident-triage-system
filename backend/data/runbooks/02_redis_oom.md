# Runbook: Redis Out of Memory (OOM) Saturation
Services: session-gateway, redis, upstash

## Symptoms
- Service emits `RedisOutOfMemoryError` (`redis.exceptions.ResponseError: OOM command not allowed when used memory > 'maxmemory'`) on write commands (`SET`, `XADD`).
- Preceded by `WARN` logs showing `used_memory_pct > 90%`, `evicted_keys = 0`, and growing `keys_without_ttl` under prefix `sess:*`.
- Session writes fail with HTTP `500` while read-only `GET` lookups may continue briefly.

## Root Cause
Redis reached its configured `maxmemory` ceiling while running with `maxmemory_policy=noeviction`, and session keys (`sess:*`) were written without expiration (`TTL`), preventing Redis from reclaiming space.

## Read-Only Diagnostic Steps
1. Check service metrics for `used_memory_bytes` vs `maxmemory_bytes`, `maxmemory_policy`, and `keys_without_ttl`.
2. Inspect recent config diffs to verify whether `SESSION_TTL_SECONDS` or eviction policy changed recently.
3. Check correlated error logs to confirm failures are isolated to write operations (`SET`).

## Mitigation and Recovery
- Restore mandatory TTLs (`SETEX` / `EX` parameter) on all ephemeral session keys (`sess:*`).
- Clean up stale session keys lacking a TTL or temporarily upgrade Redis memory tier.
- Evaluate switching non-critical cache workloads from `noeviction` to `volatile-lru` once TTLs are present.
