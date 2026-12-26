# Incident and Log Triage System

## Architecture and Stack
- Backend: Python 3.11, FastAPI (async), Pydantic v2, Pytest, Ruff
- Database and Vector Store: PostgreSQL 16 + pgvector (cloud free tier)
- Queue / Cache: Redis (Upstash free tier)
- Agent and Tools: LangGraph (stateful graph) + read-only MCP diagnostic server
- Streaming: Server-Sent Events (SSE) for live triage timeline
- Frontend: Minimal Next.js dashboard (simulate incident + live SSE timeline + RCA card)

## Hard Engineering Rules
1. Plan before coding: For every feature, write a concise plan and wait for approval before modifying files.
2. Scoped changes only: Touch only the module requested. Never refactor unrelated modules silently.
3. Async and SQL safety: Use parameterized SQL only (never f-strings in SQL). Never run blocking sync I/O inside async def routes.
4. Bounded agent loops: Every LangGraph node must use strict Pydantic schemas, explicit timeouts, a max tool-call cap (3), and a deterministic fallback (Insufficient Evidence - Escalate) when retrieval confidence is low.
5. Read-only MCP tools: MCP diagnostic tools must validate all inputs strictly and never execute arbitrary shell commands or raw SQL.
6. Tests and lint required: Every module must have Pytest unit/integration tests and pass ruff check.
7. ADR logging: Record every major architectural trade-off in docs/decisions.md.
