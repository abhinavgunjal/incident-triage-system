"""Structural tests for Day 1 PostgreSQL + pgvector schema and project config."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
SCHEMA_PATH = ROOT_DIR / "backend" / "db" / "schema.sql"
ENV_EXAMPLE_PATH = ROOT_DIR / ".env.example"
PYPROJECT_PATH = ROOT_DIR / "pyproject.toml"


@pytest.mark.unit
def test_schema_contains_required_tables_and_extension() -> None:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")

    assert "CREATE EXTENSION IF NOT EXISTS vector;" in sql
    for table in ("incidents", "log_events", "runbook_chunks", "triage_runs"):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in sql


@pytest.mark.unit
def test_incidents_uses_partial_unique_active_fingerprint_without_global_unique() -> None:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    incidents_match = re.search(
        r"CREATE TABLE IF NOT EXISTS incidents \((.*?)\);",
        sql,
        flags=re.DOTALL,
    )
    assert incidents_match is not None
    incidents_body = incidents_match.group(1)

    assert "fingerprint TEXT NOT NULL," in incidents_body
    assert "fingerprint TEXT NOT NULL UNIQUE" not in incidents_body
    assert "CREATE INDEX IF NOT EXISTS idx_incidents_fingerprint" in sql
    assert (
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_incidents_active_fingerprint\n"
        "    ON incidents (fingerprint)\n"
        "    WHERE status IN ('open', 'triaging');"
    ) in sql


@pytest.mark.unit
def test_runbook_chunks_embedding_is_nullable_vector_768_with_hnsw() -> None:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")

    assert "embedding VECTOR(768)," in sql
    assert "embedding VECTOR(768) NOT NULL" not in sql
    assert "USING hnsw (embedding vector_cosine_ops)" in sql


@pytest.mark.unit
def test_required_indexes_and_tsvector_gin_present() -> None:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")

    assert "to_tsvector(" in sql
    assert "GENERATED ALWAYS AS" in sql
    assert "USING GIN (content_tsv)" in sql
    for idx_name in (
        "idx_incidents_fingerprint",
        "idx_incidents_active_fingerprint",
        "idx_incidents_created_at",
        "idx_log_events_fingerprint",
        "idx_log_events_created_at",
        "idx_log_events_content_tsv",
        "idx_runbook_chunks_embedding_hnsw",
        "idx_runbook_chunks_content_tsv",
        "idx_runbook_chunks_created_at",
        "idx_triage_runs_fingerprint",
        "idx_triage_runs_created_at",
    ):
        assert idx_name in sql


@pytest.mark.unit
def test_triage_runs_enforces_bounded_tool_calls_cap() -> None:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")

    assert "CHECK (tool_calls_count >= 0 AND tool_calls_count <= 3)" in sql


@pytest.mark.unit
def test_gemini_config_present_in_env_example_and_pyproject() -> None:
    env_text = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
    pyproject_text = PYPROJECT_PATH.read_text(encoding="utf-8")

    for line in (
        "LLM_PROVIDER=gemini",
        "GEMINI_API_KEY=your_gemini_api_key_here",
        "LLM_MODEL=gemini-2.5-flash",
        "EMBEDDING_MODEL=gemini-embedding-001",
        "EMBEDDING_DIM=768",
    ):
        assert line in env_text

    assert "google-genai" in pyproject_text
