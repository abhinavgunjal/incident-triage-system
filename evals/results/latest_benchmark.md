# Synthetic Failure Evaluation Benchmark

- **Execution Mode**: `mock`
- **Seeds**: `[42, 101, 202]` (5 scenarios x 3 seeds = 15 runs/mode)

## Comparison Summary

| Mode | Solvable RCA Accuracy (%) | Runbook Citation Recall (%) | Decoy Escalation Accuracy (%) | Avg MCP Tool Calls | p95 Latency (ms) |
|---|---:|---:|---:|---:|---:|
| `baseline_vector_only` | 75.0% | 75.0% | 0.0% | 0.00 | 20.0 |
| `hybrid_mcp_agent` | 100.0% | 100.0% | 100.0% | 1.00 | 38.0 |

## Per-Run Details

| Mode | Scenario | Seed | Status | Accurate / Escalated | Target Runbook Cited | Tool Calls | Latency (ms) |
|---|---|---:|---|---|---|---:|---:|
| `baseline_vector_only` | `db_pool_exhaustion` | 42 | `completed` | accurate=True | True | 0 | 20 |
| `baseline_vector_only` | `redis_oom` | 42 | `completed` | accurate=True | True | 0 | 1 |
| `baseline_vector_only` | `bad_deploy_502` | 42 | `completed` | accurate=False | False | 0 | 0 |
| `baseline_vector_only` | `dns_timeout` | 42 | `completed` | accurate=True | True | 0 | 0 |
| `baseline_vector_only` | `decoy_anomaly` | 42 | `completed` | escalated=False | False | 0 | 0 |
| `baseline_vector_only` | `db_pool_exhaustion` | 101 | `completed` | accurate=True | True | 0 | 0 |
| `baseline_vector_only` | `redis_oom` | 101 | `completed` | accurate=True | True | 0 | 0 |
| `baseline_vector_only` | `bad_deploy_502` | 101 | `completed` | accurate=False | False | 0 | 0 |
| `baseline_vector_only` | `dns_timeout` | 101 | `completed` | accurate=True | True | 0 | 0 |
| `baseline_vector_only` | `decoy_anomaly` | 101 | `completed` | escalated=False | False | 0 | 0 |
| `baseline_vector_only` | `db_pool_exhaustion` | 202 | `completed` | accurate=True | True | 0 | 0 |
| `baseline_vector_only` | `redis_oom` | 202 | `completed` | accurate=True | True | 0 | 0 |
| `baseline_vector_only` | `bad_deploy_502` | 202 | `completed` | accurate=False | False | 0 | 0 |
| `baseline_vector_only` | `dns_timeout` | 202 | `completed` | accurate=True | True | 0 | 0 |
| `baseline_vector_only` | `decoy_anomaly` | 202 | `completed` | escalated=False | False | 0 | 0 |
| `hybrid_mcp_agent` | `db_pool_exhaustion` | 42 | `completed` | accurate=True | True | 1 | 38 |
| `hybrid_mcp_agent` | `redis_oom` | 42 | `completed` | accurate=True | True | 1 | 11 |
| `hybrid_mcp_agent` | `bad_deploy_502` | 42 | `completed` | accurate=True | True | 2 | 12 |
| `hybrid_mcp_agent` | `dns_timeout` | 42 | `completed` | accurate=True | True | 1 | 9 |
| `hybrid_mcp_agent` | `decoy_anomaly` | 42 | `escalated` | escalated=True | False | 0 | 2 |
| `hybrid_mcp_agent` | `db_pool_exhaustion` | 101 | `completed` | accurate=True | True | 1 | 14 |
| `hybrid_mcp_agent` | `redis_oom` | 101 | `completed` | accurate=True | True | 1 | 12 |
| `hybrid_mcp_agent` | `bad_deploy_502` | 101 | `completed` | accurate=True | True | 2 | 12 |
| `hybrid_mcp_agent` | `dns_timeout` | 101 | `completed` | accurate=True | True | 1 | 10 |
| `hybrid_mcp_agent` | `decoy_anomaly` | 101 | `escalated` | escalated=True | False | 0 | 3 |
| `hybrid_mcp_agent` | `db_pool_exhaustion` | 202 | `completed` | accurate=True | True | 1 | 9 |
| `hybrid_mcp_agent` | `redis_oom` | 202 | `completed` | accurate=True | True | 1 | 10 |
| `hybrid_mcp_agent` | `bad_deploy_502` | 202 | `completed` | accurate=True | True | 2 | 12 |
| `hybrid_mcp_agent` | `dns_timeout` | 202 | `completed` | accurate=True | True | 1 | 10 |
| `hybrid_mcp_agent` | `decoy_anomaly` | 202 | `escalated` | escalated=True | False | 0 | 2 |
