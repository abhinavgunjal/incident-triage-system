"""Unit tests for ops runbooks, Gemini embeddings, and Hybrid Search RRF."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from backend.app.services.embeddings import GeminiEmbeddingClient
from backend.app.services.retrieval import (
    DEFAULT_RRF_K,
    HYBRID_SEARCH_SQL,
    HybridRetriever,
    build_or_tsquery,
    compute_rrf_score,
)
from backend.scripts.seed_runbooks import (
    DEFAULT_RUNBOOKS_DIR,
    UPSERT_RUNBOOK_CHUNK_SQL,
    load_runbooks_from_dir,
    seed_runbook_chunks,
)

FORBIDDEN_DECOY_TERMS = ("opaquesubsystemerror", "0x7f3a", "aux-9", "telemetry-ingestor")


@pytest.mark.unit
def test_10_runbooks_exist_cover_targets_and_exclude_decoy_anomaly() -> None:
    md_files = sorted(Path(DEFAULT_RUNBOOKS_DIR).glob("*.md"))
    assert len(md_files) == 10

    combined = "\n".join(path.read_text(encoding="utf-8").lower() for path in md_files)
    for forbidden in FORBIDDEN_DECOY_TERMS:
        assert forbidden not in combined

    chunks = load_runbooks_from_dir(DEFAULT_RUNBOOKS_DIR)
    assert len(chunks) >= 30
    titles = {chunk.title for chunk in chunks}
    assert any("PostgreSQL Connection Pool Exhaustion" in title for title in titles)
    assert any("Redis Out of Memory" in title for title in titles)
    assert any("Bad Deployment Upstream 502" in title for title in titles)
    assert any("Cluster DNS Resolution Timeout" in title for title in titles)


@pytest.mark.unit
async def test_gemini_embedding_client_passes_output_dimensionality_768() -> None:
    fake_vector = [0.01] * 768
    mock_embed_fn = AsyncMock(
        return_value=SimpleNamespace(embeddings=[SimpleNamespace(values=fake_vector)])
    )
    mock_client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(embed_content=mock_embed_fn))
    )

    embedder = GeminiEmbeddingClient(
        model="gemini-embedding-001",
        output_dimensionality=768,
        client=mock_client,
    )
    vec = await embedder.embed_text("PoolTimeoutError on checkout-api")

    assert len(vec) == 768
    call_kwargs = mock_embed_fn.await_args.kwargs
    assert call_kwargs["model"] == "gemini-embedding-001"
    assert call_kwargs["config"].output_dimensionality == 768
    assert call_kwargs["config"].task_type == "RETRIEVAL_QUERY"


@pytest.mark.unit
async def test_gemini_embedding_client_rejects_wrong_dimension_length() -> None:
    mock_embed_fn = AsyncMock(
        return_value=SimpleNamespace(embeddings=[SimpleNamespace(values=[0.1] * 1536)])
    )
    mock_client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(embed_content=mock_embed_fn))
    )
    embedder = GeminiEmbeddingClient(output_dimensionality=768, client=mock_client)

    with pytest.raises(ValueError, match="expected 768"):
        await embedder.embed_text("test query")


@pytest.mark.unit
def test_rrf_fusion_math_and_hybrid_sql_structure() -> None:
    # Dual-ranked item at rank 1 in both legs beats single-leg rank 1
    both_rank_1 = compute_rrf_score(vec_rank=1, fts_rank=1, k=60)
    vec_only_1 = compute_rrf_score(vec_rank=1, fts_rank=None, k=60)
    fts_only_1 = compute_rrf_score(vec_rank=None, fts_rank=1, k=60)

    assert both_rank_1 == pytest.approx(2.0 / 61.0)
    assert vec_only_1 == pytest.approx(1.0 / 61.0)
    assert fts_only_1 == pytest.approx(1.0 / 61.0)
    assert both_rank_1 > vec_only_1

    # Single parameterized query checks
    assert "WITH vector_search AS" in HYBRID_SEARCH_SQL
    assert "fts_search AS" in HYBRID_SEARCH_SQL
    assert "embedding <=> $1" in HYBRID_SEARCH_SQL
    assert "to_tsquery('english', NULLIF($2, ''))" in HYBRID_SEARCH_SQL
    assert "FULL OUTER JOIN fts_search" in HYBRID_SEARCH_SQL
    assert "$5::integer" in HYBRID_SEARCH_SQL
    assert "LIMIT $4" in HYBRID_SEARCH_SQL
    assert "{" not in HYBRID_SEARCH_SQL

    # OR-token builder deduplicates keywords, drops stopwords, and falls back safely
    assert (
        build_or_tsquery("PoolTimeoutError from checkout-api on db and PoolTimeoutError!")
        == "pooltimeouterror | checkout | api | db"
    )
    assert build_or_tsquery("--- !!! :::") == ""


@pytest.mark.unit
async def test_hybrid_retriever_executes_parameterized_query_and_returns_citations() -> None:
    chunk_id = uuid4()
    fake_row = {
        "id": chunk_id,
        "source_path": "runbooks/01_db_pool_exhaustion.md",
        "title": "Runbook: PostgreSQL Connection Pool Exhaustion",
        "section": "Root Cause",
        "chunk_index": 1,
        "service_tags": ["checkout-api", "postgres", "asyncpg"],
        "content": "Long-running transactions hold connections open past 5000ms.",
        "metadata": json.dumps({"filename": "01_db_pool_exhaustion.md", "heading": "Root Cause"}),
        "rrf_score": 2.0 / 61.0,
        "vec_rank": 1,
        "fts_rank": 1,
        "cosine_similarity": 0.91,
        "fts_score": 0.42,
    }

    conn = MagicMock()
    conn.fetch = AsyncMock(return_value=[fake_row])
    acq_ctx = MagicMock()
    acq_ctx.__aenter__ = AsyncMock(return_value=conn)
    acq_ctx.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value = acq_ctx

    mock_embedder = MagicMock(spec=GeminiEmbeddingClient)
    mock_embedder.embed_text = AsyncMock(return_value=[0.2] * 768)

    retriever = HybridRetriever(pool=pool, embedding_client=mock_embedder)
    results = await retriever.search("PoolTimeoutError checkout-api", top_k=5)

    assert len(results) == 1
    hit = results[0]
    assert hit.id == chunk_id
    assert hit.source_path == "runbooks/01_db_pool_exhaustion.md"
    assert hit.section == "Root Cause"
    assert hit.rrf_score == pytest.approx(2.0 / (DEFAULT_RRF_K + 1))
    assert hit.metadata["filename"] == "01_db_pool_exhaustion.md"

    fetch_args = conn.fetch.await_args.args
    assert fetch_args[0] == HYBRID_SEARCH_SQL
    assert len(fetch_args[1]) == 768
    assert fetch_args[2] == "pooltimeouterror | checkout | api"
    assert fetch_args[3] == 20
    assert fetch_args[4] == 5
    assert fetch_args[5] == 60
    assert fetch_args[6] is None


@pytest.mark.unit
async def test_hybrid_retriever_applies_hnsw_iterative_scan_with_safe_fallback() -> None:
    import asyncpg

    chunk_id = uuid4()
    fake_row = {
        "id": chunk_id,
        "source_path": "runbooks/01_db_pool_exhaustion.md",
        "title": "Runbook: PostgreSQL Connection Pool Exhaustion",
        "section": "Root Cause",
        "chunk_index": 1,
        "service_tags": ["checkout-api"],
        "content": "pool exhaustion",
        "metadata": {},
        "rrf_score": 2.0 / 61.0,
        "vec_rank": 1,
        "fts_rank": 1,
        "cosine_similarity": 0.90,
        "fts_score": 0.80,
    }

    conn = MagicMock()
    conn.execute = AsyncMock()
    conn.fetch = AsyncMock(return_value=[fake_row])
    tx_ctx = MagicMock()
    tx_ctx.__aenter__ = AsyncMock(return_value=None)
    tx_ctx.__aexit__ = AsyncMock(return_value=False)
    conn.transaction.return_value = tx_ctx
    acq_ctx = MagicMock()
    acq_ctx.__aenter__ = AsyncMock(return_value=conn)
    acq_ctx.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value = acq_ctx

    retriever = HybridRetriever(pool=pool)
    hits = await retriever.search("PoolTimeoutError", query_embedding=[0.1] * 768, top_k=3)
    assert len(hits) == 1
    conn.execute.assert_awaited_once_with("SET LOCAL hnsw.iterative_scan = relaxed_order;")

    # Graceful fallback when server lacks pgvector 0.8 hnsw.iterative_scan
    conn.execute = AsyncMock(
        side_effect=asyncpg.UndefinedObjectError("unrecognized configuration parameter")
    )
    hits_fallback = await retriever.search(
        "PoolTimeoutError",
        query_embedding=[0.1] * 768,
        top_k=3,
        service_filter="checkout-api",
    )
    assert len(hits_fallback) == 1
    assert conn.fetch.await_args.args[6] == "checkout-api"


@pytest.mark.unit
async def test_seed_runbook_chunks_supports_embed_and_skip_embeddings_modes() -> None:
    chunks = load_runbooks_from_dir(DEFAULT_RUNBOOKS_DIR)[:2]

    conn = MagicMock()
    conn.executemany = AsyncMock()
    tx_ctx = MagicMock()
    tx_ctx.__aenter__ = AsyncMock(return_value=None)
    tx_ctx.__aexit__ = AsyncMock(return_value=False)
    conn.transaction.return_value = tx_ctx
    acq_ctx = MagicMock()
    acq_ctx.__aenter__ = AsyncMock(return_value=conn)
    acq_ctx.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value = acq_ctx

    mock_embedder = MagicMock(spec=GeminiEmbeddingClient)
    mock_embedder.embed_batch = AsyncMock(return_value=[[0.1] * 768, [0.2] * 768])

    embedded_count = await seed_runbook_chunks(pool, chunks, embedding_client=mock_embedder)
    assert embedded_count == 2
    mock_embedder.embed_batch.assert_awaited_once()
    sql_used, records_embedded = conn.executemany.await_args.args
    assert sql_used == UPSERT_RUNBOOK_CHUNK_SQL
    assert len(records_embedded[0][6]) == 768

    conn.executemany.reset_mock()
    skipped_count = await seed_runbook_chunks(pool, chunks, embedding_client=None)
    assert skipped_count == 2
    _, records_skipped = conn.executemany.await_args.args
    assert records_skipped[0][6] is None
