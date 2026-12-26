# Runbook: PostgreSQL Connection Pool Exhaustion
Services: checkout-api, postgres, asyncpg

## Symptoms
- Service raises `PoolTimeoutError` or `asyncpg.exceptions.TooManyConnectionsError` when acquiring connections from the pool (for example `pg-prod-01.internal`).
- Preceded by rising `WARN` logs showing slow queries (`SELECT ... FOR UPDATE`), `Lock:tuple` wait events, and `pool_active == pool_size` while `pool_waiting` climbs rapidly.
- Downstream endpoints such as `POST /api/v1/orders` return HTTP `503 Service Unavailable`.

## Root Cause
Long-running transactions or row-level lock contention hold connections open longer than the acquisition timeout (`5000ms`), exhausting the fixed `asyncpg` pool (`pool_size=20`).

## Read-Only Diagnostic Steps
1. Verify `pool_active`, `pool_waiting`, and `db_lock_waiters` in service metrics.
2. Inspect correlated slow-query logs for `blocking_pid` and `Lock:tuple` events.
3. Confirm no recent config diff unexpectedly lowered `DB_POOL_MAX_SIZE` or `DB_STATEMENT_TIMEOUT_MS`.

## Mitigation and Recovery
- Identify and terminate or fix the blocking transaction holding row locks on `orders`.
- Ensure `statement_timeout` and `idle_in_transaction_session_timeout` are enforced so stalled transactions release connections promptly.
- Tune pool sizing safely within PostgreSQL `max_connections` limits and verify `pool_waiting` drops to `0`.
