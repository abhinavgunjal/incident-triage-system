# Incident & Log Triage System

> **Live Demo:** https://incident-triage-system-psi.vercel.app  
> **Live API Health:** https://incident-triage-api-wsbx.onrender.com/healthz

Production-hardened, citation-grounded AI incident triage built with **FastAPI**, **PostgreSQL 16 + pgvector**, **Upstash Redis**, **LangGraph**, **Google Gemini**, a read-only **MCP (`MCPServer`)** diagnostic plane, resumable **Redis Streams + SSE** telemetry, **OpenTelemetry GenAI** tracing, and a **Next.js App Router** operator console.

---

## Architecture & Core Engineering Highlights

```text
Log Burst / Alertmanager v4 ──▶ SHA-256 Cluster (PG Partial Unique Index) ──▶ Upstash Redis
                                                                                  │
Next.js UI (@microsoft/fetch-event-source) ◀── Resumable SSE (/stream) ◀── LangGraph + OTel
                                                  │
   ├─ 1. classify_incident   (FATAL/ERROR/WARN prioritization + security redaction)
   ├─ 2. retrieve_runbooks   (HNSW iterative_scan + OR-token GIN RRF, k=60)
   ├─ Confidence Gate (< 0.65) ──▶ escalate_fallback ("Insufficient Evidence - Escalate")
   ├─ 3. diagnose_with_mcp   (Python hard cap <= 3 MCP calls + per-run token budget)
   └─ 4. generate_rca        (Strict Pydantic JSON + citation grounding + usage ledger)
```

- **Alert-Storm Dedup & Alertmanager v4** (`backend/app/services/fingerprint.py`, `backend/app/api/ingest.py`, `backend/app/api/webhooks.py`): Strips dynamic tokens cleanly and upserts onto partial unique index `idx_incidents_active_fingerprint` (`WHERE status IN ('open', 'triaging')`). `POST /api/v1/webhooks/alertmanager` handles constant-time `X-Webhook-Secret` validation, idempotent `firing` retries via `external_fingerprint`, and auto-resolution on `status="resolved"`.
- **Single-Query Hybrid RRF + HNSW Recall Guardrail** (`backend/app/services/retrieval.py`): Combines `768`-dim `gemini-embedding-001` HNSW search (`SET LOCAL hnsw.iterative_scan = relaxed_order` inside a savepoint) with OR-token PostgreSQL `GIN` FTS (`k = 60`), validated via `EXPLAIN (FORMAT JSON)` in CI.
- **Read-Only MCP v2 Server** (`backend/mcp_server/server.py`): Official `mcp` `MCPServer` exposing 4 Pydantic-validated read-only tools (`get_recent_deploys`, `query_related_logs`, `check_service_metrics`, `fetch_config_diff`) with `ToolAnnotations(read_only_hint=True)`, `AllowedService` allowlisting, W3C `traceparent` propagation, zero shell execution, and zero raw SQL.
- **Bounded LangGraph Agent & Token/Budget Protection** (`backend/agent/`, `backend/app/middleware/security.py`): Enforces `AGENT_MAX_TOOL_CALLS=3`, `MAX_TOKENS_PER_RUN=25000`, `asyncio.wait_for(..., timeout=30s)` with `HttpRetryOptions`, optional Redis fixed-window `WriteRateLimitMiddleware` + `DAILY_TOKEN_BUDGET` guardrails, and deterministic `Insufficient Evidence - Escalate` fallbacks.
- **Resumable Redis Streams SSE & Glass-Box Dashboard** (`backend/app/api/stream.py`, `frontend/`): Short-lock `FOR UPDATE` claims commit before opening SSE; live steps record into capped Redis Streams (`XADD`/`XRANGE` with `Last-Event-ID` resume and Postgres replay fallback). `@microsoft/fetch-event-source` halts retries on `4xx`/`429` cleanly, powering numbered citations `[1]`, expandable runbook/MCP provenance, incident lifecycle transitions (`Acknowledge`/`Resolve`/`Reopen`), human verdicts (`Confirm RCA`/`Override RCA`), faceted filters, and strict CSP/security headers (`frontend/next.config.ts`).
- **OpenTelemetry GenAI & Closed-Loop Metrics** (`backend/app/observability/`, `backend/app/api/metrics.py`): Emits `invoke_agent`, `chat`, and `execute_tool` spans with zero raw-log/PII leakage, persists per-run `input_tokens`, `output_tokens`, estimated USD spend, and W3C `trace_id`, and exposes aggregate p50/p95 latency and closed-loop operator verdict accuracy via `GET /api/v1/metrics/overview`.

---

## Live Cloud & Anti-Cheat Evaluation Results

Measured against live **Neon Postgres (`pgvector`)** and **Google Gemini** (`evals/results/latest_benchmark.md`, 5 scenarios × 3 seeds = 15 runs/mode):

| Mode | Solvable RCA Accuracy (%) | Runbook Citation Recall (%) | Decoy Escalation Accuracy (%) | Avg MCP Tool Calls | p95 Latency (ms) |
|---|---:|---:|---:|---:|---:|
| `baseline_vector_only` | 75.0% | 75.0% | 0.0% | 0.00 | 19251.0 |
| `hybrid_mcp_agent` | **100.0%** | **100.0%** | **100.0%** | **1.80** | 19291.0 |

In addition, `evals/fixtures.py` and `evals/run_eval.py` run HolmesGPT-style **anti-cheat MCP verification** (`anti_cheat_mcp_verified`): deterministic per-seed tokens (`VERIF-<seed>-<code>`, hidden from initial alert logs) injected into eval MCP tool responses verify that every solvable run actually queried MCP tools and cited grounded tool outputs (`100.0%` verified vs `0.0%` for vector-only baseline in `evals.run_eval --mode mock`).

### Key Debugging Win (`ADR-014`: `41.7%` → `100.0%` Solvable RCA Accuracy)

- **Eliminated FTS zero-recall AND-trap**: Switched from `plainto_tsquery` to parameterized OR-token `to_tsquery` (`build_or_tsquery`) + log-level prioritization, restoring FTS recall while keeping `decoy_anomaly` safely below `0.65`.
- **Fixed nested MCP payload truncation & citation matching**: Raised sanitization depth from 4 to 6 and normalized punctuation in `_has_grounded_citations`.
- **Hardened Gemini retry resilience**: Added `HttpRetryOptions` 4-attempt backoff inside a 30s node deadline, dropping live `p95` latency from `91899 ms` to `19291 ms`.

---

## Quickstart (Local Development, Migrations & Evals)

### 1. Backend API, Alembic Migrations & Cloud Verification

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate

pip install -e ".[dev]"
cp .env.example .env
# Populate DATABASE_URL, REDIS_URL (rediss://...), and GEMINI_API_KEY in .env

# Run idempotent raw-SQL Alembic migrations (0001 baseline + 0002 lifecycle/verdicts/tokens)
alembic upgrade head

python -m backend.scripts.verify_cloud
python -m backend.scripts.seed_runbooks
python -m uvicorn backend.app.main:create_app --factory --reload --host 127.0.0.1 --port 8000
```

### 2. Tests, Integration Containers & Synthetic Evals

```bash
ruff check .
pytest -v

# Optional real pgvector + Redis integration tests (requires running Postgres/pgvector & Redis):
RUN_INTEGRATION_TESTS=1 pytest -v backend/tests/test_integration_infra.py

# Deterministic CI benchmark with anti-cheat MCP verification (no external keys needed)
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

# Lint, Vitest SSE/UI unit suite & production build verification:
npm run lint && npm test && npm run build
```

---

## Deployment, CI & Architecture Decisions

- **Backend Deploy Config**: [render.yaml](render.yaml) & single-worker non-root [Dockerfile](Dockerfile) sized for 512MB free-tier RAM (health probe at `/healthz`).
- **Frontend Deploy Target**: [frontend/](frontend/) (Next.js App Router on Vercel, configured with `NEXT_PUBLIC_API_BASE_URL`).
- **CI Pipeline**: [.github/workflows/ci.yml](.github/workflows/ci.yml) runs `ruff check .` + `pytest -v` + mock anti-cheat evals (Python 3.11), a live **`pgvector/pgvector:pg16` + `redis:7-alpine`** container job (`alembic upgrade head` + `RUN_INTEGRATION_TESTS=1` + HNSW `EXPLAIN` check), and `npm run lint` + `npm test` + `npm run build` (Node 20).
- **Architectural Decision Records**: [docs/decisions.md](docs/decisions.md) (`ADR-001` through `ADR-018`).
