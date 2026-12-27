# Synthetic Failure Evaluation Benchmark

- **Execution Mode**: `live`
- **Seeds**: `[42, 101, 202]` (5 scenarios x 3 seeds = 15 runs/mode)

## Comparison Summary

| Mode | Solvable RCA Accuracy (%) | Runbook Citation Recall (%) | Decoy Escalation Accuracy (%) | Avg MCP Tool Calls | p95 Latency (ms) |
|---|---:|---:|---:|---:|---:|
| `baseline_vector_only` | 75.0% | 75.0% | 0.0% | 0.00 | 19251.0 |
| `hybrid_mcp_agent` | 100.0% | 100.0% | 100.0% | 1.80 | 19291.0 |

## Per-Run Details

| Mode | Scenario | Seed | Status | Accurate / Escalated | Target Runbook Cited | Tool Calls | Latency (ms) |
|---|---|---:|---|---|---|---:|---:|
| `baseline_vector_only` | `db_pool_exhaustion` | 42 | `escalated` | accurate=False | False | 0 | 5612 |
| `baseline_vector_only` | `redis_oom` | 42 | `completed` | accurate=True | True | 0 | 2762 |
| `baseline_vector_only` | `bad_deploy_502` | 42 | `completed` | accurate=True | True | 0 | 3035 |
| `baseline_vector_only` | `dns_timeout` | 42 | `completed` | accurate=True | True | 0 | 2429 |
| `baseline_vector_only` | `decoy_anomaly` | 42 | `completed` | escalated=False | False | 0 | 3075 |
| `baseline_vector_only` | `db_pool_exhaustion` | 101 | `escalated` | accurate=False | False | 0 | 2529 |
| `baseline_vector_only` | `redis_oom` | 101 | `completed` | accurate=True | True | 0 | 19251 |
| `baseline_vector_only` | `bad_deploy_502` | 101 | `completed` | accurate=True | True | 0 | 2277 |
| `baseline_vector_only` | `dns_timeout` | 101 | `completed` | accurate=True | True | 0 | 2583 |
| `baseline_vector_only` | `decoy_anomaly` | 101 | `completed` | escalated=False | False | 0 | 2632 |
| `baseline_vector_only` | `db_pool_exhaustion` | 202 | `completed` | accurate=True | True | 0 | 2674 |
| `baseline_vector_only` | `redis_oom` | 202 | `completed` | accurate=True | True | 0 | 2335 |
| `baseline_vector_only` | `bad_deploy_502` | 202 | `completed` | accurate=True | True | 0 | 3243 |
| `baseline_vector_only` | `dns_timeout` | 202 | `escalated` | accurate=False | False | 0 | 2579 |
| `baseline_vector_only` | `decoy_anomaly` | 202 | `completed` | escalated=False | False | 0 | 2974 |
| `hybrid_mcp_agent` | `db_pool_exhaustion` | 42 | `completed` | accurate=True | True | 2 | 6882 |
| `hybrid_mcp_agent` | `redis_oom` | 42 | `completed` | accurate=True | True | 3 | 6305 |
| `hybrid_mcp_agent` | `bad_deploy_502` | 42 | `completed` | accurate=True | True | 2 | 7787 |
| `hybrid_mcp_agent` | `dns_timeout` | 42 | `completed` | accurate=True | True | 2 | 5750 |
| `hybrid_mcp_agent` | `decoy_anomaly` | 42 | `escalated` | escalated=True | False | 0 | 940 |
| `hybrid_mcp_agent` | `db_pool_exhaustion` | 101 | `completed` | accurate=True | True | 2 | 10316 |
| `hybrid_mcp_agent` | `redis_oom` | 101 | `completed` | accurate=True | True | 3 | 6110 |
| `hybrid_mcp_agent` | `bad_deploy_502` | 101 | `completed` | accurate=True | True | 2 | 19291 |
| `hybrid_mcp_agent` | `dns_timeout` | 101 | `completed` | accurate=True | True | 2 | 14052 |
| `hybrid_mcp_agent` | `decoy_anomaly` | 101 | `escalated` | escalated=True | False | 0 | 1106 |
| `hybrid_mcp_agent` | `db_pool_exhaustion` | 202 | `completed` | accurate=True | True | 2 | 6560 |
| `hybrid_mcp_agent` | `redis_oom` | 202 | `completed` | accurate=True | True | 3 | 8245 |
| `hybrid_mcp_agent` | `bad_deploy_502` | 202 | `completed` | accurate=True | True | 2 | 7341 |
| `hybrid_mcp_agent` | `dns_timeout` | 202 | `completed` | accurate=True | True | 2 | 6338 |
| `hybrid_mcp_agent` | `decoy_anomaly` | 202 | `escalated` | escalated=True | False | 0 | 2610 |
