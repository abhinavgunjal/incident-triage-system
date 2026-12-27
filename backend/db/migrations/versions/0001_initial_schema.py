"""Initial PostgreSQL 16 + pgvector schema matching backend/db/schema.sql.

Revision ID: 0001
Revises:
Create Date: 2026-12-27 17:05:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply baseline pgvector extension, 4 tables, and indexes idempotently."""
    statements = (
        "CREATE EXTENSION IF NOT EXISTS vector;",
        """
        CREATE TABLE IF NOT EXISTS incidents (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            fingerprint TEXT NOT NULL,
            title TEXT NOT NULL,
            service TEXT NOT NULL,
            environment TEXT NOT NULL DEFAULT 'production',
            severity TEXT NOT NULL CHECK (severity IN ('sev1', 'sev2', 'sev3', 'sev4')),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'triaging', 'resolved', 'escalated')),
            first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            event_count INTEGER NOT NULL DEFAULT 1 CHECK (event_count >= 1),
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_incidents_fingerprint ON incidents (fingerprint);",
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_incidents_active_fingerprint
            ON incidents (fingerprint)
            WHERE status IN ('open', 'triaging');
        """,
        "CREATE INDEX IF NOT EXISTS idx_incidents_created_at ON incidents (created_at DESC);",
        """
        CREATE TABLE IF NOT EXISTS log_events (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            incident_id UUID REFERENCES incidents(id) ON DELETE SET NULL,
            fingerprint TEXT NOT NULL,
            service TEXT NOT NULL,
            environment TEXT NOT NULL DEFAULT 'production',
            level TEXT NOT NULL CHECK (level IN ('DEBUG', 'INFO', 'WARN', 'ERROR', 'FATAL')),
            trace_id TEXT,
            request_id TEXT,
            message TEXT NOT NULL,
            error_type TEXT,
            stack_trace TEXT,
            attributes JSONB NOT NULL DEFAULT '{}'::jsonb,
            occurred_at TIMESTAMPTZ NOT NULL,
            content_tsv TSVECTOR GENERATED ALWAYS AS (
                to_tsvector(
                    'english',
                    coalesce(service, '') || ' '
                    || coalesce(error_type, '') || ' '
                    || coalesce(message, '') || ' '
                    || coalesce(stack_trace, '')
                )
            ) STORED,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_log_events_fingerprint ON log_events (fingerprint);",
        "CREATE INDEX IF NOT EXISTS idx_log_events_created_at ON log_events (created_at DESC);",
        """
        CREATE INDEX IF NOT EXISTS idx_log_events_incident_occurred
            ON log_events (incident_id, occurred_at DESC);
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_log_events_content_tsv
            ON log_events USING GIN (content_tsv);
        """,
        """
        CREATE TABLE IF NOT EXISTS runbook_chunks (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            source_path TEXT NOT NULL,
            title TEXT NOT NULL,
            section TEXT,
            chunk_index INTEGER NOT NULL CHECK (chunk_index >= 0),
            service_tags TEXT[] NOT NULL DEFAULT '{}'::text[],
            content TEXT NOT NULL,
            content_tsv TSVECTOR GENERATED ALWAYS AS (
                to_tsvector(
                    'english',
                    coalesce(title, '') || ' '
                    || coalesce(section, '') || ' '
                    || coalesce(content, '')
                )
            ) STORED,
            embedding VECTOR(768),
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_runbook_chunks_source_chunk UNIQUE (source_path, chunk_index)
        );
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_runbook_chunks_embedding_hnsw
            ON runbook_chunks USING hnsw (embedding vector_cosine_ops)
            WITH (m = 16, ef_construction = 64);
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_runbook_chunks_content_tsv
            ON runbook_chunks USING GIN (content_tsv);
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_runbook_chunks_created_at
            ON runbook_chunks (created_at DESC);
        """,
        """
        CREATE TABLE IF NOT EXISTS triage_runs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            incident_id UUID NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
            fingerprint TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'running'
                CHECK (
                    status IN (
                        'queued',
                        'running',
                        'completed',
                        'escalated',
                        'failed',
                        'timed_out'
                    )
                ),
            tool_calls_count INTEGER NOT NULL DEFAULT 0
                CHECK (tool_calls_count >= 0 AND tool_calls_count <= 3),
            retrieval_confidence DOUBLE PRECISION
                CHECK (
                    retrieval_confidence IS NULL
                    OR (retrieval_confidence >= 0.0 AND retrieval_confidence <= 1.0)
                ),
            root_cause TEXT,
            evidence_summary JSONB NOT NULL DEFAULT '[]'::jsonb,
            recommended_actions JSONB NOT NULL DEFAULT '[]'::jsonb,
            timeline_events JSONB NOT NULL DEFAULT '[]'::jsonb,
            fallback_reason TEXT,
            started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            completed_at TIMESTAMPTZ,
            latency_ms INTEGER CHECK (latency_ms IS NULL OR latency_ms >= 0),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_triage_runs_fingerprint ON triage_runs (fingerprint);",
        "CREATE INDEX IF NOT EXISTS idx_triage_runs_created_at ON triage_runs (created_at DESC);",
        """
        CREATE INDEX IF NOT EXISTS idx_triage_runs_incident_created
            ON triage_runs (incident_id, created_at DESC);
        """,
    )
    for stmt in statements:
        op.execute(stmt.strip())


def downgrade() -> None:
    """Drop baseline tables cleanly in dependency order."""
    op.execute("DROP TABLE IF EXISTS triage_runs;")
    op.execute("DROP TABLE IF EXISTS log_events;")
    op.execute("DROP TABLE IF EXISTS runbook_chunks;")
    op.execute("DROP TABLE IF EXISTS incidents;")
