"""Real PostgreSQL (pgvector) + Redis integration tests gated by RUN_INTEGRATION_TESTS=1."""

from __future__ import annotations

import asyncio
import json
import math
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config

from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.services.redis_client import RedisQueueClient
from backend.app.services.retrieval import HybridRetriever
from backend.db.pool import close_db_pool, create_db_pool

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_INTEGRATION_TESTS") != "1",
        reason="Set RUN_INTEGRATION_TESTS=1 to run real pgvector and Redis integration tests.",
    ),
]

REPO_ROOT = Path(__file__).resolve().parents[2]


def _integration_settings(*, key_prefix: str | None = None) -> Settings:
    """Build Settings from environment without requiring a local .env file."""
    return Settings(
        _env_file=None,
        database_url=os.environ["DATABASE_URL"],
        redis_url=os.environ["REDIS_URL"],
        gemini_api_key=os.getenv("GEMINI_API_KEY", "ci-integration-placeholder-key"),
        redis_key_prefix=key_prefix or f"ci-{uuid4().hex[:8]}",
    )


def _deterministic_unit_vector(dim: int, angle_seed: int) -> list[float]:
    """Generate a reproducible non-zero 768-dimensional unit vector."""
    raw = [math.sin((idx + 1) * 0.13 + angle_seed * 0.37) for idx in range(dim)]
    norm = math.sqrt(sum(v * v for v in raw)) or 1.0
    return [v / norm for v in raw]


def _collect_plan_nodes(node: dict[str, Any], out: list[dict[str, Any]]) -> None:
    """Recursively collect every PostgreSQL EXPLAIN JSON node in a plan tree."""
    out.append(node)
    for child in node.get("Plans") or []:
        if isinstance(child, dict):
            _collect_plan_nodes(child, out)


def _run_alembic_upgrade_head() -> None:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    command.upgrade(cfg, "head")


async def test_alembic_upgrade_head_applies_schema_and_0002_columns() -> None:
    """Run alembic upgrade head cleanly and verify pgvector, 4 tables, and 0002 columns."""
    await asyncio.to_thread(_run_alembic_upgrade_head)

    settings = _integration_settings()
    pool = await create_db_pool(settings)
    try:
        async with pool.acquire(timeout=5.0) as conn:
            has_vector = await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM pg_extension WHERE extname = 'vector');"
            )
            assert has_vector is True

            tables = {
                row["table_name"]
                for row in await conn.fetch(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public';
                    """
                )
            }
            assert {"incidents", "log_events", "runbook_chunks", "triage_runs"}.issubset(tables)

            incident_cols = {
                row["column_name"]
                for row in await conn.fetch(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = 'incidents';
                    """
                )
            }
            assert {"acknowledged_at", "resolved_at", "external_fingerprint"}.issubset(
                incident_cols
            )

            run_cols = {
                row["column_name"]
                for row in await conn.fetch(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = 'triage_runs';
                    """
                )
            }
            assert {
                "human_verdict",
                "verdict_note",
                "verdict_at",
                "input_tokens",
                "output_tokens",
            }.issubset(run_cols)

            indexes = {
                row["indexname"]
                for row in await conn.fetch(
                    """
                    SELECT indexname
                    FROM pg_indexes
                    WHERE schemaname = 'public';
                    """
                )
            }
            assert {
                "idx_incidents_active_fingerprint",
                "idx_runbook_chunks_embedding_hnsw",
                "idx_runbook_chunks_content_tsv",
            }.issubset(indexes)
    finally:
        await close_db_pool(pool)


async def test_alertmanager_webhook_end_to_end_with_real_postgres_and_redis() -> None:
    """Verify Alertmanager firing, duplicate retry dedup, and resolution against real Postgres."""
    prefix = f"ci-am-{uuid4().hex[:8]}"
    settings = _integration_settings(key_prefix=prefix)
    pool = await create_db_pool(settings)
    redis_client = RedisQueueClient.from_settings(settings)

    app = create_app(settings)
    app.state.db_pool = pool
    app.state.redis_client = redis_client

    unique_fp = f"amfp-{uuid4().hex[:12]}"
    service_name = f"checkout-ci-{uuid4().hex[:6]}"
    starts_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    firing_payload = {
        "version": "4",
        "groupKey": f"{service_name}:HighPoolWait",
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "fingerprint": unique_fp,
                "startsAt": starts_at,
                "labels": {
                    "alertname": "PostgresPoolExhaustedCI",
                    "service": service_name,
                    "environment": "staging",
                    "severity": "critical",
                },
                "annotations": {
                    "summary": "CI Alertmanager firing pool saturation probe",
                },
            }
        ],
    }

    created_ids: list[UUID] = []
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            first_resp = await client.post("/api/v1/webhooks/alertmanager", json=firing_payload)
            assert first_resp.status_code == 200
            first_data = first_resp.json()
            assert first_data["incidents_created"] == 1
            assert first_data["firing_ingested"] == 1
            incident_id = UUID(first_data["incident_ids"][0])
            created_ids.append(incident_id)

            retry_resp = await client.post("/api/v1/webhooks/alertmanager", json=firing_payload)
            assert retry_resp.status_code == 200
            retry_data = retry_resp.json()
            assert retry_data["incidents_created"] == 0
            assert retry_data["firing_ingested"] == 1
            assert retry_data["incident_ids"] == [str(incident_id)]

            resolved_payload = {
                **firing_payload,
                "status": "resolved",
                "alerts": [
                    {
                        **firing_payload["alerts"][0],
                        "status": "resolved",
                        "endsAt": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                    }
                ],
            }
            res_resp = await client.post("/api/v1/webhooks/alertmanager", json=resolved_payload)
            assert res_resp.status_code == 200
            res_data = res_resp.json()
            assert res_data["incidents_resolved"] == 1
            assert res_data["incident_ids"] == [str(incident_id)]

        async with pool.acquire(timeout=5.0) as conn:
            row = await conn.fetchrow(
                """
                SELECT status, event_count, resolved_at, external_fingerprint
                FROM incidents
                WHERE id = $1;
                """,
                incident_id,
            )
            assert row is not None
            assert row["status"] == "resolved"
            assert row["event_count"] == 2
            assert row["resolved_at"] is not None
            assert row["external_fingerprint"] is not None
    finally:
        if created_ids:
            async with pool.acquire(timeout=5.0) as conn, conn.transaction():
                await conn.execute("DELETE FROM log_events WHERE incident_id = $1;", created_ids[0])
                await conn.execute("DELETE FROM incidents WHERE id = $1;", created_ids[0])
        await redis_client._client.delete(redis_client.queue_key)
        await redis_client.close()
        await close_db_pool(pool)


async def test_redis_streams_xadd_and_exclusive_xrange_resume_real_redis() -> None:
    """Verify Redis Streams XADD + exclusive XRANGE Last-Event-ID replay on real Redis 7."""
    settings = _integration_settings()
    redis_client = RedisQueueClient.from_settings(settings)
    incident_id = uuid4()
    stream_key = redis_client.stream_key(incident_id)

    try:
        assert await redis_client.ping() is True
        id1 = await redis_client.append_stream_event(
            incident_id,
            "classified",
            {"step": "classify_incident", "detail": "ci-step-1"},
        )
        id2 = await redis_client.append_stream_event(
            incident_id,
            "runbooks_retrieved",
            {"step": "retrieve_runbooks", "detail": "ci-step-2"},
        )
        id3 = await redis_client.append_stream_event(
            incident_id,
            "done",
            {"status": "completed", "incident_id": str(incident_id)},
        )
        assert id1 is not None and "-" in id1
        assert id2 is not None and "-" in id2
        assert id3 is not None and "-" in id3

        all_events = await redis_client.read_stream_events(incident_id, last_id="0-0")
        assert [ev["event"] for ev in all_events] == [
            "classified",
            "runbooks_retrieved",
            "done",
        ]

        resumed = await redis_client.read_stream_events(incident_id, last_id=id1)
        assert [ev["id"] for ev in resumed] == [id2, id3]
        assert [ev["event"] for ev in resumed] == ["runbooks_retrieved", "done"]

        at_end = await redis_client.read_stream_events(incident_id, last_id=id3)
        assert at_end == []
    finally:
        await redis_client._client.delete(stream_key)
        await redis_client.close()


async def test_pgvector_hnsw_explain_uses_hnsw_index_and_hybrid_search_returns_rows() -> None:
    """Seed 768-dim vectors and verify EXPLAIN (FORMAT JSON) selects the HNSW index."""
    settings = _integration_settings()
    pool = await create_db_pool(settings)
    source_prefix = f"ci/test_hnsw_{uuid4().hex[:8]}"
    row_count = 30

    explain_sql = """
    EXPLAIN (FORMAT JSON)
    WITH vector_search AS (
        SELECT
            id,
            ROW_NUMBER() OVER (ORDER BY embedding <=> $1 ASC) AS vec_rank,
            (1.0::double precision - (embedding <=> $1)) AS cosine_similarity
        FROM runbook_chunks
        WHERE embedding IS NOT NULL
          AND ($3::text IS NULL OR $3 = ANY(service_tags))
        ORDER BY embedding <=> $1 ASC
        LIMIT $2
    )
    SELECT * FROM vector_search;
    """

    try:
        async with pool.acquire(timeout=5.0) as conn:
            async with conn.transaction():
                for idx in range(row_count):
                    vec = _deterministic_unit_vector(768, idx)
                    content = (
                        f"PostgreSQL connection pool exhaustion remediation chunk {idx}"
                        if idx == 0
                        else f"Routine cluster telemetry diagnostic note number {idx}"
                    )
                    await conn.execute(
                        """
                        INSERT INTO runbook_chunks (
                            source_path,
                            title,
                            section,
                            chunk_index,
                            service_tags,
                            content,
                            embedding,
                            metadata
                        )
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb);
                        """,
                        f"{source_prefix}/rb_{idx:02d}.md",
                        f"CI Runbook {idx}",
                        "Diagnosis",
                        0,
                        ["checkout-api"] if idx == 0 else ["telemetry-ingestor"],
                        content,
                        vec,
                        json.dumps({"ci": True}),
                    )

            await conn.execute("ANALYZE runbook_chunks;")

            query_vec = _deterministic_unit_vector(768, 0)
            async with conn.transaction():
                await conn.execute("SET LOCAL enable_seqscan = off;")
                raw_plan = await conn.fetchval(explain_sql, query_vec, 10, None)

        plan_root = json.loads(raw_plan) if isinstance(raw_plan, str) else raw_plan
        assert isinstance(plan_root, list) and len(plan_root) == 1
        all_nodes: list[dict[str, Any]] = []
        _collect_plan_nodes(plan_root[0]["Plan"], all_nodes)

        node_types = {str(n.get("Node Type", "")) for n in all_nodes}
        index_names = {str(n.get("Index Name", "")) for n in all_nodes if n.get("Index Name")}
        seq_scans_on_chunks = [
            n
            for n in all_nodes
            if n.get("Node Type") == "Seq Scan" and n.get("Relation Name") == "runbook_chunks"
        ]

        assert "idx_runbook_chunks_embedding_hnsw" in index_names
        assert node_types & {"Index Scan", "Index Only Scan", "Bitmap Index Scan"}
        assert seq_scans_on_chunks == []

        retriever = HybridRetriever(pool=pool)
        hits = await retriever.search(
            query_text="PostgreSQL connection pool exhaustion checkout-api",
            query_embedding=query_vec,
            top_k=3,
            service_filter="checkout-api",
        )
        assert len(hits) >= 1
        assert hits[0].title == "CI Runbook 0"
        assert hits[0].vec_rank == 1
        assert hits[0].fts_rank is not None
        assert hits[0].rrf_score > 0.0
    finally:
        async with pool.acquire(timeout=5.0) as conn:
            await conn.execute(
                "DELETE FROM runbook_chunks WHERE source_path LIKE $1;",
                f"{source_prefix}/%",
            )
        await close_db_pool(pool)
