# Runbook: Disk Volume Exhaustion (ENOSPC)
Services: audit-archiver, storage

## Symptoms
- Services fail writes with `OSError: [Errno 28] No space left on device` (`ENOSPC`).
- Local log rotation stalls and database/queue volumes switch read-only.

## Root Cause
Unrotated debug logs, orphaned temporary files, or stalled WAL archiving filled 100% of the mounted persistent volume.

## Read-Only Diagnostic Steps
1. Check disk utilization metrics (`disk_used_pct >= 99%`) and inode saturation.
2. Identify largest directories from telemetry snapshots.

## Mitigation and Recovery
- Truncate or archive old compressed logs and expand PVC storage capacity.
- Verify write probes succeed and alert thresholds clear.
