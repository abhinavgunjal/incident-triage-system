# Runbook: Upstream Third-Party API Rate Limiting (HTTP 429)
Services: webhook-dispatcher, external-api

## Symptoms
- Outbound API requests fail with `HTTP 429 Too Many Requests` and `Retry-After` headers.
- Aggressive immediate retries amplify request rate and extend cooldown windows.

## Root Cause
Traffic burst or unjittered retry storm exceeded the partner API's token bucket quota.

## Read-Only Diagnostic Steps
1. Check outbound HTTP status breakdown (`429` percentage) and retry rate in metrics.
2. Verify recent deploys or cron batch schedules that increased concurrency.

## Mitigation and Recovery
- Honor `Retry-After` headers with exponential backoff plus jitter and reduce worker concurrency.
- Enable client-side token-bucket rate limiting to stay under partner quotas.
