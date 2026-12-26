# System Architecture (Day 1 Baseline)

## Overview
The Incident and Log Triage System ingests structured service logs, deduplicates active incidents by deterministic fingerprint, performs hybrid retrieval over runbooks (vector + full-text search), runs a bounded LangGraph diagnostic agent with a read-only MCP tool server, and streams live triage updates via SSE.

## Day 1 Directory Layout
- `backend/app/` — FastAPI application (`api/`, `models/`, `services/`), scaffolded for Day 2+
- `backend/db/schema.sql` — PostgreSQL 16 + pgvector schema (`incidents`, `log_events`, `runbook_chunks`, `triage_runs`)
- `backend/agent/` — Bounded LangGraph workflow package placeholder
- `backend/mcp_server/` — Read-only MCP diagnostic server placeholder
- `evals/generate_logs.py` — Standalone seeded synthetic log generator (5 scenarios)
- `docs/` — Architecture overview and ADR log (`decisions.md`)

## Data Model Summary
```text
incidents (1) ──< log_events (N)
    │
    └──< triage_runs (N)

runbook_chunks (standalone corpus with HNSW vector + GIN FTS indexes)
```

- **`incidents`**: Active uniqueness is scoped via partial unique index `idx_incidents_active_fingerprint` (`WHERE status IN ('open', 'triaging')`), allowing closed/resolved fingerprints to re-open cleanly on recurring outages.
- **`log_events`**: Stores structured telemetry, generated `content_tsv` (`GIN`), `fingerprint` index, and `created_at` index.
- **`runbook_chunks`**: Stores markdown sections, generated `content_tsv` (`GIN`), and nullable `VECTOR(768)` embeddings (`HNSW` cosine distance) aligned with `gemini-embedding-001`.
- **`triage_runs`**: Audits LangGraph execution state, enforces `tool_calls_count <= 3` at the DB level, and preserves `timeline_events` for SSE replay.
