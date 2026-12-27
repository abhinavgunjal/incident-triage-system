"""Add incident lifecycle timestamps, external_fingerprint, and triage verdicts/tokens.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-27 17:06:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Extend incidents and triage_runs idempotently for lifecycle & closed-loop verdicts."""
    statements = (
        "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS acknowledged_at TIMESTAMPTZ;",
        "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMPTZ;",
        "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS external_fingerprint TEXT;",
        """
        DO $$
        DECLARE
            c_name TEXT;
        BEGIN
            FOR c_name IN
                SELECT conname
                FROM pg_constraint
                WHERE conrelid = 'incidents'::regclass
                  AND contype = 'c'
                  AND pg_get_constraintdef(oid) ILIKE '%status%'
            LOOP
                EXECUTE format('ALTER TABLE incidents DROP CONSTRAINT %I', c_name);
            END LOOP;
        END $$;
        """,
        """
        ALTER TABLE incidents
            ADD CONSTRAINT incidents_status_check
            CHECK (status IN ('open', 'triaging', 'acknowledged', 'resolved', 'escalated'));
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_incidents_external_fingerprint
            ON incidents (external_fingerprint)
            WHERE external_fingerprint IS NOT NULL;
        """,
        "ALTER TABLE triage_runs ADD COLUMN IF NOT EXISTS human_verdict TEXT;",
        "ALTER TABLE triage_runs DROP CONSTRAINT IF EXISTS triage_runs_human_verdict_check;",
        """
        ALTER TABLE triage_runs
            ADD CONSTRAINT triage_runs_human_verdict_check
            CHECK (human_verdict IS NULL OR human_verdict IN ('confirmed', 'overridden'));
        """,
        "ALTER TABLE triage_runs ADD COLUMN IF NOT EXISTS verdict_note TEXT;",
        "ALTER TABLE triage_runs ADD COLUMN IF NOT EXISTS verdict_at TIMESTAMPTZ;",
        "ALTER TABLE triage_runs ADD COLUMN IF NOT EXISTS input_tokens INTEGER;",
        "ALTER TABLE triage_runs DROP CONSTRAINT IF EXISTS triage_runs_input_tokens_check;",
        """
        ALTER TABLE triage_runs
            ADD CONSTRAINT triage_runs_input_tokens_check
            CHECK (input_tokens IS NULL OR input_tokens >= 0);
        """,
        "ALTER TABLE triage_runs ADD COLUMN IF NOT EXISTS output_tokens INTEGER;",
        "ALTER TABLE triage_runs DROP CONSTRAINT IF EXISTS triage_runs_output_tokens_check;",
        """
        ALTER TABLE triage_runs
            ADD CONSTRAINT triage_runs_output_tokens_check
            CHECK (output_tokens IS NULL OR output_tokens >= 0);
        """,
    )
    for stmt in statements:
        op.execute(stmt.strip())


def downgrade() -> None:
    """Revert lifecycle, verdict, and token columns cleanly."""
    statements = (
        "ALTER TABLE triage_runs DROP CONSTRAINT IF EXISTS triage_runs_output_tokens_check;",
        "ALTER TABLE triage_runs DROP COLUMN IF EXISTS output_tokens;",
        "ALTER TABLE triage_runs DROP CONSTRAINT IF EXISTS triage_runs_input_tokens_check;",
        "ALTER TABLE triage_runs DROP COLUMN IF EXISTS input_tokens;",
        "ALTER TABLE triage_runs DROP COLUMN IF EXISTS verdict_at;",
        "ALTER TABLE triage_runs DROP COLUMN IF EXISTS verdict_note;",
        "ALTER TABLE triage_runs DROP CONSTRAINT IF EXISTS triage_runs_human_verdict_check;",
        "ALTER TABLE triage_runs DROP COLUMN IF EXISTS human_verdict;",
        "DROP INDEX IF EXISTS idx_incidents_external_fingerprint;",
        "ALTER TABLE incidents DROP CONSTRAINT IF EXISTS incidents_status_check;",
        """
        ALTER TABLE incidents
            ADD CONSTRAINT incidents_status_check
            CHECK (status IN ('open', 'triaging', 'resolved', 'escalated'));
        """,
        "ALTER TABLE incidents DROP COLUMN IF EXISTS external_fingerprint;",
        "ALTER TABLE incidents DROP COLUMN IF EXISTS resolved_at;",
        "ALTER TABLE incidents DROP COLUMN IF EXISTS acknowledged_at;",
    )
    for stmt in statements:
        op.execute(stmt.strip())
