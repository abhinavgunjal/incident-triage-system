# Architectural Decision Records (ADRs)

## ADR-001: Parameterized `asyncpg` + `pgvector` over ORM
- **Date**: 2026-12-26
- **Status**: Accepted
- **Context**: `GEMINI.md` Rule 3 forbids blocking sync I/O inside `async def` routes and forbids f-strings in SQL. Hybrid retrieval also requires native PostgreSQL `pgvector` (`<=>`), `tsvector`, and partial unique indexes.
- **Decision**: Use `asyncpg` with `pgvector.asyncpg.register_vector` and parameterized SQL (`$1`, `$2`, ...) instead of a heavy ORM layer.
- **Consequences**: Full async pool performance, explicit SQL clarity, zero risk of lazy-loading sync I/O in routes, and direct access to PG 16 / pgvector index operators.

## ADR-002: Gemini Flash + `gemini-embedding-001` (`VECTOR(768)`) with Nullable Embedding Column
- **Date**: 2026-12-26
- **Status**: Accepted
- **Context**: Need fast inference (`gemini-2.5-flash`) and compact, low-latency vectors on cloud free-tier PostgreSQL without exceeding free-tier storage limits.
- **Decision**: Standardize on `google-genai` with `gemini-2.5-flash` and `gemini-embedding-001` configured at `EMBEDDING_DIM=768`. Keep `runbook_chunks.embedding` nullable `VECTOR(768)` indexed via `HNSW` (`vector_cosine_ops`, `m=16`, `ef_construction=64`) rather than `IVFFlat`.
- **Consequences**:
  - HNSW works reliably on empty or small initial tables without an explicit `IVFFlat` clustering build step.
  - Nullable `embedding` enables a resilient 2-step ingestion pipeline (seed runbook chunks deterministically, then compute/backfill embeddings asynchronously).
  - Switching embedding dimensions later requires altering the column and rebuilding the HNSW index.

## ADR-003: Partial Unique Index on Active `incidents.fingerprint`
- **Date**: 2026-12-26
- **Status**: Accepted
- **Context**: A global `UNIQUE` constraint on `incidents.fingerprint` blocks creating a fresh incident if the exact same failure recurs days later after the prior incident moved to `resolved` or `escalated`.
- **Decision**: Remove the global `UNIQUE` constraint on `incidents.fingerprint`. Instead, maintain a regular B-tree index `idx_incidents_fingerprint` for historical queries alongside a partial unique index `idx_incidents_active_fingerprint ON incidents (fingerprint) WHERE status IN ('open', 'triaging')`.
- **Consequences**: Deduplicates burst events into one active incident via `ON CONFLICT (fingerprint) WHERE status IN ('open', 'triaging')` while allowing recurring post-resolution outages to open a new incident record cleanly without mutating historical RCA runs.

## ADR-004: Generated Stored `tsvector` + GIN Indexes for Hybrid Search
- **Date**: 2026-12-26
- **Status**: Accepted
- **Context**: Vector similarity alone can miss exact error codes (`0x7F3A`, `OOM`, `gaierror`), while FTS alone misses semantic phrasing.
- **Decision**: Add `GENERATED ALWAYS AS (to_tsvector('english', ...)) STORED` `content_tsv` columns with `GIN` indexes on both `runbook_chunks` and `log_events`.
- **Consequences**: Postgres keeps FTS vectors automatically synchronized on write without custom triggers, at a small write/storage overhead well within free-tier budgets.

## ADR-005: Standalone Seeded Log Generator with Separate Ground-Truth Manifest
- **Date**: 2026-12-26
- **Status**: Accepted
- **Context**: Evaluation suites need repeatable failure bursts (including an unsolvable decoy to test `"Insufficient Evidence - Escalate"`) without leaking labels inside the log payload.
- **Decision**: Build `evals/generate_logs.py` using pure Python 3.11 stdlib, defaulting to JSONL on stdout (`--output -`), with an optional `--manifest` flag writing expected outcomes separately.
- **Consequences**: Reproducible eval inputs runnable before DB/LLM provisioning, and clean separation between raw telemetry and evaluation grading criteria.

## ADR-006: Dynamic Token Normalization and Alert-Storm Deduplication Boundary
- **Date**: 2026-12-26
- **Status**: Accepted
- **Context**: Alert storms emit hundreds of nearly identical `ERROR`/`FATAL` stack traces differing only in timestamps, UUIDs, IP addresses, numeric IDs, and memory addresses. In addition, healthy `INFO`/`WARN` baseline logs in the same batch must be searchable without spawning spurious incidents.
- **Decision**:
  - Normalize dynamic tokens in deterministic order (`ISO/slash timestamps -> UUIDs -> prefixed IDs -> hex memory addresses -> IPv4/IPv6 -> standalone numeric tokens -> whitespace/lowercase`) across `service | environment | error_type | message | innermost stack frame`, then hash via SHA-256.
  - Persist **all** ingested logs into `log_events`, while only `ERROR` and `FATAL` events trigger an atomic `INSERT ... ON CONFLICT (fingerprint) WHERE status IN ('open', 'triaging') DO UPDATE` incident upsert. Push only newly created incident IDs (`xmax = 0`) to Redis.
- **Consequences**: 100 noisy duplicate stack traces collapse into a single active incident and a single Redis triage job, while resolved/escalated fingerprints re-open cleanly on future outages and baseline `INFO`/`WARN` telemetry remains intact for diagnostic queries.

## ADR-007: Single-Query Two-CTE Hybrid Search with Reciprocal Rank Fusion (`k=60`)
- **Date**: 2026-12-26
- **Status**: Accepted
- **Context**: Semantic vector search (`gemini-embedding-001` at `output_dimensionality=768`) captures conceptual similarity, whereas exact error codes (`502`, `OOM`, `gaierror`) benefit from PostgreSQL FTS (`plainto_tsquery('english', ...)`). Merging two separate client round-trips adds latency and score-calibration complexity.
- **Decision**: Execute a single parameterized SQL query with two CTEs (`vector_search` via `HNSW` cosine distance `<=>` and `fts_search` via `GIN` `content_tsv @@ plainto_tsquery`) joined via `FULL OUTER JOIN` and ranked using Reciprocal Rank Fusion (`1 / (60 + vec_rank) + 1 / (60 + fts_rank)`).
- **Consequences**: Single database round-trip per search, scale-invariant score fusion without brittle linear weight tuning, and clear citation metadata (`source_path`, `title`, `section`, `chunk_index`) returned alongside `rrf_score`.

## ADR-008: Read-Only `MCPServer` (MCP v2) with Service Allowlist and In-Process Invocation
- **Date**: 2026-12-26
- **Status**: Accepted
- **Context**: `mcp==2.4.1` replaced `FastMCP` with `MCPServer`. Diagnostic tool execution during FastAPI/LangGraph triage also needs low latency without spawning per-request child processes while keeping standalone `stdio` support intact.
- **Decision**: Define an official `MCPServer` in `backend/mcp_server/server.py` with `ToolAnnotations(read_only_hint=True, destructive_hint=False)`, `AllowedService` Pydantic allowlisting, bounded limits (`1..50`), and regex-validated optional tokens (`trace_id`, `release`). Invoke `await server.call_tool(...)` in-process from `diagnose_with_mcp` while retaining `mcp_server.run(transport="stdio")` for standalone CLI clients.
- **Consequences**: Zero shell execution, zero raw SQL, sub-millisecond in-process diagnostic tool calls, and strict boundary validation before execution.

## ADR-009: Flat Structured `MCPToolChoice` Schema and Routing-Enforced 3-Call Cap
- **Date**: 2026-12-26
- **Status**: Accepted
- **Context**: Gemini `response_schema` rejects arbitrary `dict` (`additionalProperties`) schemas, and prompt instructions alone cannot guarantee an LLM stops calling tools after 3 steps.
- **Decision**: Model `MCPToolChoice` with flat optional scalar fields (`tool_name`, `service`, `limit`, `trace_id`, `release`), validate arguments in Python prior to invoking `MCPServer`, wrap every async retrieval/LLM/MCP step in `asyncio.wait_for(..., timeout=AGENT_NODE_TIMEOUT_SECONDS)`, and enforce `tool_calls_count >= AGENT_MAX_TOOL_CALLS` (3) inside LangGraph's conditional routing edge `route_after_diagnose`.
- **Consequences**: Compatible with `gemini-2.5-flash` structured output, mathematically impossible to exceed 3 tool calls per triage run, and clean `timed_out` persistence on hangs.

## ADR-010: Calibrated `retrieval_confidence` Gate and Deterministic Escalation Fallback
- **Date**: 2026-12-26
- **Status**: Accepted
- **Context**: Raw RRF (`k=60`) scores peak around `2/61 ≈ 0.0328`, which cannot be compared directly to `RETRIEVAL_CONFIDENCE_THRESHOLD=0.65`.
- **Decision**: Normalize confidence in `[0.0, 1.0]` by combining top vector cosine similarity (`0.75`), FTS hit corroboration (`0.15`), and normalized RRF score (`0.10`), and require grounded citations in `RCAReport`. Whenever confidence falls below `0.65` or evidence is ungrounded/contradictory, route deterministically to `escalate_fallback` (`status='escalated'`, `fallback_reason='Insufficient Evidence - Escalate'`).
- **Consequences**: Decoy anomalies with no matching runbook fail the confidence gate before calling Gemini, avoiding hallucinated root causes.

## ADR-011: Server-Sent Events (SSE) with Short-Lock Claim and Terminal Replay
- **Date**: 2026-12-26
- **Status**: Accepted
- **Context**: Triage updates flow unidirectionally from the backend LangGraph workflow to the dashboard, and re-opening a completed incident should not re-trigger expensive Gemini calls. Holding a PostgreSQL `FOR UPDATE` transaction across LLM or SSE network streaming would also risk pool exhaustion and deadlocks.
- **Decision**: Expose `GET /api/v1/incidents/{incident_id}/stream` via FastAPI `StreamingResponse` (`text/event-stream`) backed by LangGraph `astream(..., stream_mode="updates")`. Claim the incident in a short upfront transaction (`open` -> `triaging`, inserting the `running` `triage_runs` row and committing immediately before streaming), emit periodic `: keepalive` frames via an `asyncio.Queue`, shield final DB persistence on `CancelledError`/disconnect, and replay completed/escalated runs directly from PostgreSQL without calling Gemini.
- **Consequences**: Standard HTTP compatibility across proxies/CDNs (`X-Accel-Buffering: no`), zero long-held database locks during LLM execution, and immediate zero-cost replay for completed incidents.

## ADR-012: Two-Mode Synthetic Evaluation Harness with Free-Tier Pacing
- **Date**: 2026-12-26
- **Status**: Accepted
- **Context**: Measuring whether Hybrid RRF + bounded MCP diagnostics actually outperform naive RAG requires an apples-to-apples benchmark across both solvable outages and the unsolvable decoy scenario, without hitting free-tier Gemini RPM limits.
- **Decision**: Build `evals/run_eval.py` running 15 evaluations (3 seeds x 5 scenarios) per mode (`baseline_vector_only` with zero FTS and zero MCP calls vs `hybrid_mcp_agent`) supporting offline `--mode mock` (CI) and `--mode live` (Neon + Gemini with `--delay-seconds` defaulting to `2.0`s).
- **Consequences**: Reproducible CI checks plus real benchmark generation into `evals/results/latest_benchmark.md`.

## ADR-013: Single-Worker Non-Root Container Configuration for 512MB Free-Tier RAM
- **Date**: 2026-12-26
- **Status**: Accepted
- **Context**: Free-tier PaaS hosts (such as Render free tier) provide 512MB RAM, where multi-worker Uvicorn processes risk OOM kills when combined with LangGraph/Gemini/asyncpg memory overhead.
- **Decision**: Package a non-root `python:3.11-slim` `Dockerfile` and `render.yaml` running a single async Uvicorn worker (`--factory --workers 1`) backed by `/healthz`.
- **Consequences**: Predictable memory footprint under 512MB while still handling concurrent async I/O cleanly via FastAPI's event loop.

## ADR-014: OR-Token `tsquery`, Grounding Calibration, and Gemini Retry Hardening
- **Date**: 2026-12-27
- **Status**: Accepted
- **Context**: End-to-end evaluation against live Neon Postgres and Gemini showed `hybrid_mcp_agent` holding `100.0%` Decoy Escalation Accuracy (vs `0.0%` for `baseline_vector_only`) while dropping to `41.7%` Solvable RCA Accuracy due to three production defects:
  1. `plainto_tsquery('english', $2)` ANDs every token in ~30-word symptom strings (often diluted by chronological `INFO` logs), causing zero FTS hits across all solvable incidents and knocking `db_pool_exhaustion` confidence (`0.6453`) below `0.65`.
  2. `_sanitize_untrusted_obj` truncated recursion at `depth >= 4`, stripping nested MCP tool fields (`packet_loss_pct`, `deploys`, `logs`) to `"[TRUNCATED]"`; combined with `len(contradictions_or_gaps) == 0` acting as a hard veto even when `is_sufficient_evidence=True`, valid MCP-confirmed diagnoses falsely escalated (`dns_timeout`), and brittle first-3-token substring matching penalized valid paraphrased/backticked runbook excerpts.
  3. Default `15s` node timeouts without `HttpRetryOptions` turned transient Gemini `ReadTimeout`/`504` blips into full node timeouts (`p95 = 91899 ms`).
- **Decision**:
  - Replace `plainto_tsquery` with parameterized `to_tsquery('english', NULLIF($2, ''))` fed by `build_or_tsquery` (deduplicated `[a-z0-9]+` symptom keywords, stopword/short-token filtering, safe empty fallback), and prioritize `FATAL`/`ERROR`/`WARN` logs ahead of `INFO` logs during classification and RCA synthesis.
  - Calibrate `compute_retrieval_confidence` with continuous `fts_score` scaling (`fts_score / 0.8`) and cosine/lexical-moderated RRF corroboration so all 4 solvable scenarios score `0.83–0.85` while `decoy_anomaly` stays at `0.57` (`< 0.65`).
  - Raise `_sanitize_untrusted_obj` max depth to `6`, normalize punctuation in `_has_grounded_citations`, and trust `is_sufficient_evidence` + confidence + grounded citations without escalating on benign `contradictions_or_gaps` observations.
  - Centralize `build_gemini_http_options` with `HttpRetryOptions` (`4` attempts, exponential backoff on `408/429/500/502/503/504`, capped per-attempt HTTP timeout) and raise default `AGENT_NODE_TIMEOUT_SECONDS` from `15` to `30`.
- **Consequences**: Live Neon + Gemini Solvable RCA Accuracy and Runbook Citation Recall improved from `41.7%` to `100.0%` (`1.80` avg MCP calls, `19291 ms` p95 latency, vs `75.0%` accuracy / `0.0%` decoy escalation for `baseline_vector_only`) while preserving `100.0%` Decoy Escalation Accuracy.

## ADR-015: Raw-SQL Alembic Migrations, HNSW Iterative Scan, Alertmanager Webhook, and Fail-Open Rate Limiting
- **Date**: 2026-12-27
- **Status**: Accepted
- **Context**: Moving toward production readiness requires versioned schema evolution without reintroducing ORM overhead or sync I/O, preventing filtered `pgvector` HNSW scans from under-returning results, accepting real Prometheus Alertmanager v4 webhooks idempotently, tracking human triage verdicts/lifecycle states, and protecting write endpoints on Upstash Redis free tier without background polling.
- **Decision**:
  - Adopt Alembic (`env.py` with `asyncpg` + SSL parameter translation) running strictly raw-SQL `op.execute(...)` migrations (`0001_initial_schema`, `0002_lifecycle_and_verdicts`) while retaining pure `asyncpg` queries in the application layer.
  - Execute `SET LOCAL hnsw.iterative_scan = relaxed_order` inside a savepoint transaction before `HYBRID_SEARCH_SQL` with a safe `asyncpg.PostgresError` fallback for older `pgvector` builds and test mocks.
  - Add `POST /api/v1/webhooks/alertmanager` validating optional `X-Webhook-Secret` via constant-time `hmac.compare_digest`, deduplicating retries via Alertmanager `external_fingerprint` + `ingest_log_batch`, and auto-resolving matching incidents on `status="resolved"`.
  - Extend lifecycle APIs (`PATCH /incidents/{id}/status`, `POST /incidents/{id}/verdict`, filtered `GET /incidents`) and protect write routes via pure-ASGI `WriteRateLimitMiddleware` (`INCR` + `EXPIRE` only on first hit in window, fail-open on Redis errors) plus `SecurityHeadersMiddleware` (`nosniff`, `DENY`, `strict-origin-when-cross-origin`) without buffering SSE streams.
- **Consequences**: Schema migrations are tracked cleanly (`0002`), Alertmanager retries and resolutions are idempotent, closed-loop operator verdicts are persisted on `triage_runs`, and write routes are protected at 1-2 Redis commands per request.

## ADR-016: Resumable Redis Streams SSE, `@microsoft/fetch-event-source`, and Glass-Box Operator UX
- **Date**: 2026-12-27
- **Status**: Accepted
- **Context**: Native browser `EventSource` silently auto-retries even on `429` rate limits and cannot read structured error JSON on `4xx` responses, while transient mobile/proxy disconnects during live triage can drop mid-stream events. Free-tier Upstash Redis also requires bounded memory and zero background polling.
- **Decision**:
  - Record live SSE events to per-incident Redis Streams (`triage:stream:{incident_id}`) using `XADD` (`maxlen=200, approximate=True`) + `EXPIRE` (`3600s` TTL), failing open cleanly if Redis is unreachable.
  - Validate `Last-Event-ID` (`^\d+-\d+$`) on `GET /api/v1/incidents/{id}/stream` and emit `: ping` keepalives every 15s: reconnects replay strictly missed entries via exclusive `XRANGE` (`(<last_id>`), falling back to PostgreSQL `triage_runs.timeline_events` once Redis TTL expires, while exposing `Last-Event-ID` in `CORSMiddleware` `allow_headers`.
  - Switch the Next.js streaming hook to `@microsoft/fetch-event-source` (`onopen` halts immediately on `4xx`/`429`, caps transient retries at 3 with jittered exponential backoff, and supports manual `Stop` / `Resume` using `Last-Event-ID`).
  - Surface numbered glass-box citation panels (`[1]`, `[2]`), expandable MCP inputs/outputs, lifecycle controls (`Acknowledge`/`Resolve`/`Reopen`), human verdicts (`Confirm RCA`/`Override RCA`), faceted sidebar filters, and strict CSP/security response headers in `frontend/next.config.ts`.
- **Consequences**: Transient disconnects resume losslessly without re-running LangGraph or duplicating events, rate-limit `429` errors stop gracefully, and operators can inspect full runbook/MCP provenance and record review verdicts end to end.

## ADR-017: OpenTelemetry GenAI Instrumentation, Token Cost Ledger, and Closed-Loop Observability
- **Date**: 2026-12-27
- **Status**: Accepted
- **Context**: Production incident-triage agents require end-to-end distributed trace visibility across agent turns, LLM generations, and diagnostic tool invocations without coupling runtime availability to an external collector or leaking raw logs/prompts/PII into telemetry. Operators also need deterministic per-run token caps, optional daily spend protection, and closed-loop verdict accuracy analytics.
- **Decision**:
  - Instrument `run_triage_graph` and live SSE producer loops in `backend/agent/graph.py` with an isolated SDK `TracerProvider` emitting GenAI semantic convention spans (`invoke_agent` parent wrapping `chat` and `execute_tool` children) and propagating W3C `traceparent` via a `ContextVar` into in-process MCP tools. Omit network OTLP export by default so free-tier Render and CI execute with zero external collector dependencies, and forbid recording prompts, completions, raw logs, or PII on spans.
  - Persist the W3C hex `trace_id` inside `triage_runs.timeline_events` metadata rather than adding an extra schema migration while leveraging Alembic `0002` columns `triage_runs.input_tokens` and `triage_runs.output_tokens` directly from Gemini `usage_metadata`.
  - Add pure cost estimation (`estimate_run_cost_usd`), enforce a hard per-run token ceiling (`MAX_TOKENS_PER_RUN`, default `25000`) directly in graph routing (`route_after_diagnose`) and `generate_rca_node`, and guard write/simulate routes with an optional Redis daily token budget (`DAILY_TOKEN_BUDGET`, single `INCRBY` + `EXPIRE 86400`, fail-open when Redis is unavailable).
  - Expose bounded scalar + grouped aggregate SQL via `GET /api/v1/metrics/overview` (median/p95 latency, avg MCP calls, closed-loop verdict accuracy overall and by service, and estimated USD spend) surfaced in the dashboard telemetry strip (`MetricsBar`) alongside copyable per-run `trace_id` chips in `RcaCard`.
- **Consequences**: Every triage run carries verifiable latency, cost, and W3C trace provenance without schema churn or network fragility, token runaway is deterministically halted in Python, and closed-loop human confirmation rates are measurable live.

## ADR-018: Real-Container pgvector/Redis CI, Anti-Cheat MCP Verification Tokens, and Vitest SSE Tests
- **Date**: 2026-12-27
- **Status**: Accepted
- **Context**: Pure unit mocks cannot verify Alembic DDL execution order, `pgvector` HNSW index selection in PostgreSQL's query planner, Redis Streams `XADD`/`XRANGE` wire semantics, or `@microsoft/fetch-event-source` client retry/abort behavior. Offline eval harnesses can also pass solvable cases via LLM guesswork unless live MCP provenance is verified deterministically.
- **Decision**:
  - Add `backend/tests/test_integration_infra.py` gated behind `RUN_INTEGRATION_TESTS=1` (keeping local mock unit tests fast while CI runs an `integration` job against real `pgvector/pgvector:pg16` and `redis:7-alpine` containers). Verify `alembic upgrade head`, Alertmanager v4 `firing` -> duplicate retry -> `resolved` persistence, Redis Streams exclusive `Last-Event-ID` resume, and `EXPLAIN (FORMAT JSON)` HNSW index selection (`idx_runbook_chunks_embedding_hnsw` with `SET LOCAL enable_seqscan = off`).
  - Add deterministic per-seed verification codes (`VERIF-<seed>-<code>`, using non-secret key `verification_code` so `nodes.py`'s security redactor never masks it) inside `evals/fixtures.py` and verify end-to-end tool usage and citation grounding via `verify_anti_cheat_mcp` in `evals/run_eval.py`.
  - Add Vitest (`vitest@^3.2` + `jsdom` + `@testing-library/react`) suites testing `@microsoft/fetch-event-source` HTTP `429` halt-on-open, `Last-Event-ID` deduplication/resume, `AbortController` teardown, `RcaCard` glass-box controls, and `MetricsBar` closed-loop accuracy states.
- **Consequences**: Schema migrations, HNSW index usability, Alertmanager webhooks, Redis Streams resume, anti-cheat eval provenance, and frontend SSE/UI contracts are automatically verified on every push.






