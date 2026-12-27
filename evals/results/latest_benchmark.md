# Synthetic Failure Evaluation Benchmark

- **Execution Mode**: `live`
- **Seeds**: `[42, 101, 202]` (5 scenarios x 3 seeds = 15 runs/mode)

## Comparison Summary

| Mode | Solvable RCA Accuracy (%) | Runbook Citation Recall (%) | Decoy Escalation Accuracy (%) | Avg MCP Tool Calls | p95 Latency (ms) |
|---|---:|---:|---:|---:|---:|
| `baseline_vector_only` | 100.0% | 100.0% | 0.0% | 0.00 | 23157.0 |
| `hybrid_mcp_agent` | 41.7% | 41.7% | 100.0% | 1.47 | 91899.0 |

## Per-Run Details

| Mode | Scenario | Seed | Status | Accurate / Escalated | Target Runbook Cited | Tool Calls | Latency (ms) |
|---|---|---:|---|---|---|---:|---:|
| `baseline_vector_only` | `db_pool_exhaustion` | 42 | `completed` | accurate=True | True | 0 | 4318 |
| `baseline_vector_only` | `redis_oom` | 42 | `completed` | accurate=True | True | 0 | 3816 |
| `baseline_vector_only` | `bad_deploy_502` | 42 | `completed` | accurate=True | True | 0 | 7067 |
| `baseline_vector_only` | `dns_timeout` | 42 | `completed` | accurate=True | True | 0 | 2479 |
| `baseline_vector_only` | `decoy_anomaly` | 42 | `completed` | escalated=False | False | 0 | 3927 |
| `baseline_vector_only` | `db_pool_exhaustion` | 101 | `completed` | accurate=True | True | 0 | 23157 |
| `baseline_vector_only` | `redis_oom` | 101 | `completed` | accurate=True | True | 0 | 2721 |
| `baseline_vector_only` | `bad_deploy_502` | 101 | `completed` | accurate=True | True | 0 | 3018 |
| `baseline_vector_only` | `dns_timeout` | 101 | `completed` | accurate=True | True | 0 | 2679 |
| `baseline_vector_only` | `decoy_anomaly` | 101 | `completed` | escalated=False | False | 0 | 2824 |
| `baseline_vector_only` | `db_pool_exhaustion` | 202 | `completed` | accurate=True | True | 0 | 2666 |
| `baseline_vector_only` | `redis_oom` | 202 | `completed` | accurate=True | True | 0 | 5430 |
| `baseline_vector_only` | `bad_deploy_502` | 202 | `completed` | accurate=True | True | 0 | 2547 |
| `baseline_vector_only` | `dns_timeout` | 202 | `completed` | accurate=True | True | 0 | 2696 |
| `baseline_vector_only` | `decoy_anomaly` | 202 | `completed` | escalated=False | False | 0 | 10265 |
| `hybrid_mcp_agent` | `db_pool_exhaustion` | 42 | `escalated` | accurate=False | False | 0 | 1192 |
| `hybrid_mcp_agent` | `redis_oom` | 42 | `completed` | accurate=True | True | 3 | 7446 |
| `hybrid_mcp_agent` | `bad_deploy_502` | 42 | `completed` | accurate=True | True | 3 | 13367 |
| `hybrid_mcp_agent` | `dns_timeout` | 42 | `timed_out` | accurate=False | False | 1 | 91899 |
| `hybrid_mcp_agent` | `decoy_anomaly` | 42 | `escalated` | escalated=True | False | 0 | 959 |
| `hybrid_mcp_agent` | `db_pool_exhaustion` | 101 | `escalated` | accurate=False | False | 0 | 929 |
| `hybrid_mcp_agent` | `redis_oom` | 101 | `completed` | accurate=True | True | 3 | 5889 |
| `hybrid_mcp_agent` | `bad_deploy_502` | 101 | `escalated` | accurate=False | False | 2 | 7177 |
| `hybrid_mcp_agent` | `dns_timeout` | 101 | `escalated` | accurate=False | False | 2 | 6528 |
| `hybrid_mcp_agent` | `decoy_anomaly` | 101 | `escalated` | escalated=True | False | 0 | 974 |
| `hybrid_mcp_agent` | `db_pool_exhaustion` | 202 | `escalated` | accurate=False | False | 0 | 936 |
| `hybrid_mcp_agent` | `redis_oom` | 202 | `completed` | accurate=True | True | 2 | 6710 |
| `hybrid_mcp_agent` | `bad_deploy_502` | 202 | `completed` | accurate=True | True | 3 | 47876 |
| `hybrid_mcp_agent` | `dns_timeout` | 202 | `escalated` | accurate=False | False | 3 | 7275 |
| `hybrid_mcp_agent` | `decoy_anomaly` | 202 | `escalated` | escalated=True | False | 0 | 894 |
