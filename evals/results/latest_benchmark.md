# Synthetic Failure Evaluation Benchmark

- **Execution Mode**: `live`
- **Seeds**: `[42, 101, 202]` (5 scenarios x 3 seeds = 15 runs/mode)

## Comparison Summary

| Mode | Solvable RCA Accuracy (%) | Runbook Citation Recall (%) | Decoy Escalation Accuracy (%) | Avg MCP Tool Calls | p95 Latency (ms) |
|---|---:|---:|---:|---:|---:|
| `baseline_vector_only` | 100.0% | 100.0% | 0.0% | 0.00 | 13162.0 |
| `hybrid_mcp_agent` | 50.0% | 50.0% | 100.0% | 1.40 | 36471.0 |

## Per-Run Details

| Mode | Scenario | Seed | Status | Accurate / Escalated | Target Runbook Cited | Tool Calls | Latency (ms) |
|---|---|---:|---|---|---|---:|---:|
| `baseline_vector_only` | `db_pool_exhaustion` | 42 | `completed` | accurate=True | True | 0 | 3300 |
| `baseline_vector_only` | `redis_oom` | 42 | `completed` | accurate=True | True | 0 | 13162 |
| `baseline_vector_only` | `bad_deploy_502` | 42 | `completed` | accurate=True | True | 0 | 2932 |
| `baseline_vector_only` | `dns_timeout` | 42 | `completed` | accurate=True | True | 0 | 2709 |
| `baseline_vector_only` | `decoy_anomaly` | 42 | `completed` | escalated=False | False | 0 | 2293 |
| `baseline_vector_only` | `db_pool_exhaustion` | 101 | `completed` | accurate=True | True | 0 | 2742 |
| `baseline_vector_only` | `redis_oom` | 101 | `completed` | accurate=True | True | 0 | 3042 |
| `baseline_vector_only` | `bad_deploy_502` | 101 | `completed` | accurate=True | True | 0 | 2797 |
| `baseline_vector_only` | `dns_timeout` | 101 | `completed` | accurate=True | True | 0 | 2976 |
| `baseline_vector_only` | `decoy_anomaly` | 101 | `completed` | escalated=False | False | 0 | 8661 |
| `baseline_vector_only` | `db_pool_exhaustion` | 202 | `completed` | accurate=True | True | 0 | 5103 |
| `baseline_vector_only` | `redis_oom` | 202 | `completed` | accurate=True | True | 0 | 4039 |
| `baseline_vector_only` | `bad_deploy_502` | 202 | `completed` | accurate=True | True | 0 | 2686 |
| `baseline_vector_only` | `dns_timeout` | 202 | `completed` | accurate=True | True | 0 | 2624 |
| `baseline_vector_only` | `decoy_anomaly` | 202 | `completed` | escalated=False | False | 0 | 2739 |
| `hybrid_mcp_agent` | `db_pool_exhaustion` | 42 | `escalated` | accurate=False | False | 0 | 1100 |
| `hybrid_mcp_agent` | `redis_oom` | 42 | `completed` | accurate=True | True | 2 | 5508 |
| `hybrid_mcp_agent` | `bad_deploy_502` | 42 | `completed` | accurate=True | True | 3 | 6014 |
| `hybrid_mcp_agent` | `dns_timeout` | 42 | `completed` | accurate=True | True | 2 | 8433 |
| `hybrid_mcp_agent` | `decoy_anomaly` | 42 | `escalated` | escalated=True | False | 0 | 900 |
| `hybrid_mcp_agent` | `db_pool_exhaustion` | 101 | `escalated` | accurate=False | False | 0 | 862 |
| `hybrid_mcp_agent` | `redis_oom` | 101 | `escalated` | accurate=False | False | 2 | 8102 |
| `hybrid_mcp_agent` | `bad_deploy_502` | 101 | `completed` | accurate=True | True | 3 | 36471 |
| `hybrid_mcp_agent` | `dns_timeout` | 101 | `escalated` | accurate=False | False | 2 | 6741 |
| `hybrid_mcp_agent` | `decoy_anomaly` | 101 | `escalated` | escalated=True | False | 0 | 886 |
| `hybrid_mcp_agent` | `db_pool_exhaustion` | 202 | `escalated` | accurate=False | False | 0 | 1183 |
| `hybrid_mcp_agent` | `redis_oom` | 202 | `completed` | accurate=True | True | 2 | 5457 |
| `hybrid_mcp_agent` | `bad_deploy_502` | 202 | `completed` | accurate=True | True | 3 | 11033 |
| `hybrid_mcp_agent` | `dns_timeout` | 202 | `escalated` | accurate=False | False | 2 | 13399 |
| `hybrid_mcp_agent` | `decoy_anomaly` | 202 | `escalated` | escalated=True | False | 0 | 855 |
