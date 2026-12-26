# Runbook: Kafka Consumer Group Lag and Rebalance Storm
Services: billing-consumer, kafka

## Symptoms
- Event processing falls behind with rapidly rising `consumer_lag` across partitions and `CommitFailedError: Commit cannot be completed since the group has already rebalanced`.
- Worker pods show repeated `Revoking previously assigned partitions` log messages.

## Root Cause
Individual message processing exceeded `max.poll.interval.ms`, causing the broker coordinator to evict consumers and trigger continuous rebalance loops.

## Read-Only Diagnostic Steps
1. Check consumer lag metrics by topic partition and rebalance frequency.
2. Inspect logs for slow downstream handlers between `poll()` calls.

## Mitigation and Recovery
- Reduce `max.poll.records` or increase `max.poll.interval.ms` to bound per-batch processing time.
- Pause non-critical downstream enrichments until lag drains below alert thresholds.
