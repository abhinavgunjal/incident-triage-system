# Incident & Log Triage System

> **Live Demo:** _Pending deployment (add Vercel dashboard URL + Render `/healthz` URL here)_

Bounded, citation-grounded AI incident triage built with **FastAPI**, **PostgreSQL 16 + pgvector**, **Upstash Redis**, **LangGraph**, **Google Gemini**, a read-only **MCP (`MCPServer`)** diagnostic plane, live **Server-Sent Events (SSE)** streaming, and a **Next.js App Router** dashboard.

---

## Architecture & Core Engineering Highlights

```text
Log Burst ──▶ SHA-256 Fingerprint Cluster (PG Partial Unique Index) ──▶ Redis Queue
                                                                            │
Next.js UI ◀── SSE Stream (/incidents/{id}/stream) ◀── LangGraph Workflow ◀─┘
                   │
                   ├─ 1. classify_incident   (FATAL/ERROR/WARN log prioritization)
                   ├─ 2. retrieve_runbooks   (Single-query pgvector HNSW + OR-token GIN RRF, k=60)
                   ├─ Confidence Gate (< 0.65) ──▶ escalate_fallback ("Insufficient Evidence - Escalate")
                   ├─ 3. diagnose_with_mcp   (Python edge hard cap: <= 3 read-only MCP calls)
                   └─ 4. generate_rca        (Strict Pydantic JSON + citation grounding check)
```

- **Alert-Storm SHA-256 Deduplication** (`backend/app/services/fingerprint.py`, `backend/app/api/ingest.py`, `backend/db/schema.sql`): Strips dynamic tokens (timestamps, UUIDs, prefixed IDs, hex addresses, IPs, numeric IDs) and upserts active failures onto partial unique index `idx_incidents_active_fingerprint` (`WHERE status IN ('open', 'triaging')`), pushing only newly opened incidents (`xmax = 0`) onto Upstash Redis so resolved/escalated outages reopen cleanly on recurrence.
- **Single-Query Two-CTE Hybrid RRF** (`backend/app/services/retrieval.py`): Fuses 768-dimensional `gemini-embedding-001` `pgvector` HNSW cosine search and PostgreSQL `GIN` FTS via OR-token `to_tsquery('english', NULLIF($2, ''))` inside one parameterized SQL query (`k = 60`).
- **Read-Only MCP v2 Server** (`backend/mcp_server/server.py`): Official `mcp` `MCPServer` exposing 4 Pydantic-validated read-only diagnostic tools (`get_recent_deploys`, `query_related_logs`, `check_service_metrics`, `fetch_config_diff`) with `ToolAnnotations(read_only_hint=True)`, `AllowedService` allowlisting, zero shell execution, and zero raw SQL, invoked in-process (or standalone over `stdio`).
- **Bounded LangGraph Agent** (`backend/agent/graph.py`, `backend/agent/nodes.py`, `backend/agent/state.py`): Graph routing enforces `AGENT_MAX_TOOL_CALLS=3` mechanically (never prompt-only), wraps every node in `asyncio.wait_for(..., timeout=30s)` with `HttpRetryOptions` backoff, gates low retrieval confidence (`< 0.65`), and falls back deterministically to `Insufficient Evidence - Escalate`.
- **Short-Lock SSE Streaming & Replay** (`backend/app/api/stream.py`): Claims incidents with a brief `FOR UPDATE` transaction committed before opening the stream, emits live node events (`classified`, `runbooks_retrieved`, `mcp_tool_called`, `rca_generated`, `escalated`, `timed_out`, `failed`, `done`) with keepalives, shields DB cleanup on client disconnect, and replays terminal runs without re-calling Gemini.
- **Next.js Operations Dashboard** (`frontend/`): Dark-mode App Router UI featuring a 5-scenario simulator bar (`POST /api/v1/simulate/{scenario}`), real-time `EventSource` timeline with an `X / 3 MCP calls` meter, structured RCA / amber Escalation card, and incident history sidebar.

---

## Live Cloud Evaluation Results

Measured against live **Neon Postgres (`pgvector`)** and **Google Gemini** (`evals/results/latest_benchmark.md`, 5 scenarios × 3 seeds = 15 runs per mode):

| Mode | Solvable RCA Accuracy (%) | Runbook Citation Recall (%) | Decoy Escalation Accuracy (%) | Avg MCP Tool Calls | p95 Latency (ms) |
|---|---:|---:|---:|---:|---:|
| `baseline_vector_only` | 75.0% | 75.0% | 0.0% | 0.00 | 19251.0 |
| `hybrid_mcp_agent` | **100.0%** | **100.0%** | **100.0%** | **1.80** | 19291.0 |

### Key Debugging Win (`ADR-014`: `41.7%` → `100.0%` Solvable RCA Accuracy)

Running the full live Neon + Gemini suite exposed three production issues that offline mocks hid:

- **Eliminated FTS zero-recall AND-trap (`db_pool_exhaustion`: `0.6453` → `0.8343`)**: `plainto_tsquery('english', $2)` required every word across ~30-word queries diluted with baseline `INFO` logs to match a single chunk; switching to parameterized OR-token `to_tsquery` (`build_or_tsquery`), prioritizing `FATAL`/`ERROR`/`WARN` logs, and scaling FTS strength continuously restored FTS recall while keeping `decoy_anomaly` safely below threshold (`0.5708 < 0.65`).
- **Fixed nested MCP payload truncation & post-MCP false escalations**: `_sanitize_untrusted_obj` previously truncated recursion at `depth >= 4`, stripping nested MCP fields (`deploys`, `logs`, `dns_resolver.packet_loss_pct`) to `"[TRUNCATED]"` and triggering `contradictions_or_gaps` vetoes on valid RCAs; raising `_MAX_SANITIZE_DEPTH` to `6`, normalizing punctuation in `_has_grounded_citations`, and honoring `is_sufficient_evidence=True` fixed all post-MCP drops.
- **Hardened Gemini retry resilience**: Centralized `build_gemini_http_options` (`HttpRetryOptions` with 4-attempt backoff + capped 15s per-attempt HTTP timeout inside a 30s node deadline), cutting live `p95` latency from `91899 ms` to `19291 ms` with zero timeouts.

---

## Quickstart (Local Development & Evals)

### 1. Backend API & Cloud Provisioning

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate

pip install -e ".[dev]"
cp .env.example .env
# Populate DATABASE_URL, REDIS_URL (rediss://...), and GEMINI_API_KEY in .env

# Apply idempotent schema to PostgreSQL + pgvector
python -c "import asyncio, pathlib, asyncpg; from backend.app.config import get_settings
async def main():
    c = await asyncpg.connect(get_settings().require_database_url())
    try: await c.execute(pathlib.Path('backend/db/schema.sql').read_text(encoding='utf-8'))
    finally: await c.close()
asyncio.run(main())"
```

Verify Postgres/Redis/Gemini connectivity, seed runbooks, and start the FastAPI server:

```bash
python -m backend.scripts.verify_cloud
python -m backend.scripts.seed_runbooks
python -m uvicorn backend.app.main:create_app --factory --reload --host 127.0.0.1 --port 8000
```

### 2. Tests, Linting & Synthetic Evals

```bash
ruff check .
pytest -v

# Deterministic CI benchmark (no external keys needed)
python -m evals.run_eval --mode mock

# Live Neon + Gemini benchmark with free-tier RPM pacing
python -m evals.run_eval --mode live --delay-seconds 4
```

### 3. Next.js Demo Dashboard (`frontend/`)

```bash
cd frontend
cp .env.example .env.local
npm install
npm run dev
# Lint & production build verification:
npm run lint && npm run build
```

---

## Deployment & Architecture Decisions

- **Backend Deploy Config**: [render.yaml](render.yaml) & single-worker non-root [Dockerfile](Dockerfile) sized for 512MB free-tier RAM (health probe at `/healthz`).
- **Frontend Deploy Target**: [frontend/](frontend/) (Next.js App Router, configured with `NEXT_PUBLIC_API_BASE_URL`).
- **CI Pipeline**: [.github/workflows/ci.yml](.github/workflows/ci.yml) runs `ruff check .` + `pytest -v` on Python 3.11 and `npm ci` + `npm run lint` + `npm run build` on Node 20.
- **Architectural Decision Records**: [docs/decisions.md](docs/decisions.md) (`ADR-001` through `ADR-014`).
