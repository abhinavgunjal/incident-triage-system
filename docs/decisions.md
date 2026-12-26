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

