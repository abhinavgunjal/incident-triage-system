"""Hybrid runbook retrieval combining pgvector HNSW and PostgreSQL GIN FTS via RRF."""

from __future__ import annotations

import inspect
import json
import logging
import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import asyncpg
from pydantic import BaseModel, Field

from backend.app.services.embeddings import GeminiEmbeddingClient

logger = logging.getLogger(__name__)

SET_HNSW_ITERATIVE_SCAN_SQL = "SET LOCAL hnsw.iterative_scan = relaxed_order;"

DEFAULT_RRF_K = 60
DEFAULT_FTS_MAX_TOKENS = 24
_ALLOWED_SHORT_FTS_TOKENS = frozenset({"db", "io", "ip", "v1", "v2"})
_FTS_STOPWORDS = frozenset(
    {
        "after",
        "all",
        "and",
        "are",
        "before",
        "between",
        "completed",
        "during",
        "for",
        "from",
        "http",
        "into",
        "not",
        "over",
        "prior",
        "that",
        "the",
        "this",
        "under",
        "using",
        "was",
        "were",
        "when",
        "while",
        "with",
        "within",
        "without",
    }
)

HYBRID_SEARCH_SQL = """
WITH vector_search AS (
    SELECT
        id,
        ROW_NUMBER() OVER (ORDER BY embedding <=> $1 ASC) AS vec_rank,
        (1.0::double precision - (embedding <=> $1)) AS cosine_similarity
    FROM runbook_chunks
    WHERE embedding IS NOT NULL
      AND ($6::text IS NULL OR $6 = ANY(service_tags))
    ORDER BY embedding <=> $1 ASC
    LIMIT $3
),
fts_search AS (
    SELECT
        id,
        ROW_NUMBER() OVER (
            ORDER BY ts_rank_cd(content_tsv, to_tsquery('english', NULLIF($2, ''))) DESC
        ) AS fts_rank,
        ts_rank_cd(
            content_tsv,
            to_tsquery('english', NULLIF($2, ''))
        )::double precision AS fts_score
    FROM runbook_chunks
    WHERE NULLIF($2, '') IS NOT NULL
      AND content_tsv @@ to_tsquery('english', NULLIF($2, ''))
      AND ($6::text IS NULL OR $6 = ANY(service_tags))
    ORDER BY fts_score DESC
    LIMIT $3
),
fused AS (
    SELECT
        COALESCE(v.id, f.id) AS id,
        (
            COALESCE(1.0::double precision / ($5::integer + v.vec_rank), 0.0::double precision)
            + COALESCE(1.0::double precision / ($5::integer + f.fts_rank), 0.0::double precision)
        ) AS rrf_score,
        v.vec_rank,
        f.fts_rank,
        v.cosine_similarity,
        f.fts_score
    FROM vector_search v
    FULL OUTER JOIN fts_search f ON v.id = f.id
)
SELECT
    rc.id,
    rc.source_path,
    rc.title,
    rc.section,
    rc.chunk_index,
    rc.service_tags,
    rc.content,
    rc.metadata,
    fused.rrf_score,
    fused.vec_rank,
    fused.fts_rank,
    fused.cosine_similarity,
    fused.fts_score
FROM fused
JOIN runbook_chunks rc ON rc.id = fused.id
ORDER BY fused.rrf_score DESC, fused.cosine_similarity DESC NULLS LAST
LIMIT $4;
"""


class RetrievedChunk(BaseModel):
    """Ranked runbook chunk returned by Hybrid Search with citation metadata."""

    id: UUID
    source_path: str
    title: str
    section: str | None = None
    chunk_index: int
    service_tags: list[str] = Field(default_factory=list)
    content: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    rrf_score: float
    vec_rank: int | None = None
    fts_rank: int | None = None
    cosine_similarity: float | None = None
    fts_score: float | None = None


def build_or_tsquery(
    raw_query: str,
    *,
    max_tokens: int = DEFAULT_FTS_MAX_TOKENS,
) -> str:
    """Build a safe OR-token tsquery string from deduplicated alphanumeric symptom keywords."""
    if max_tokens < 1:
        msg = f"max_tokens must be >= 1, got {max_tokens}"
        raise ValueError(msg)
    tokens: list[str] = []
    seen: set[str] = set()
    for token in re.findall(r"[a-z0-9]+", raw_query.lower()):
        if token in _FTS_STOPWORDS:
            continue
        if len(token) < 3 and token not in _ALLOWED_SHORT_FTS_TOKENS:
            continue
        if token in seen:
            continue
        seen.add(token)
        tokens.append(token)
        if len(tokens) >= max_tokens:
            break
    return " | ".join(tokens)


def compute_rrf_score(
    vec_rank: int | None,
    fts_rank: int | None,
    k: int = DEFAULT_RRF_K,
) -> float:
    """Compute Reciprocal Rank Fusion score: sum(1 / (k + rank)) across legs."""
    if k < 1:
        msg = f"RRF constant k must be >= 1, got {k}"
        raise ValueError(msg)
    score = 0.0
    if vec_rank is not None:
        if vec_rank < 1:
            msg = f"vec_rank must be >= 1, got {vec_rank}"
            raise ValueError(msg)
        score += 1.0 / (k + vec_rank)
    if fts_rank is not None:
        if fts_rank < 1:
            msg = f"fts_rank must be >= 1, got {fts_rank}"
            raise ValueError(msg)
        score += 1.0 / (k + fts_rank)
    return score


def _decode_metadata(raw_metadata: Any) -> dict[str, Any]:
    """Decode JSONB metadata returned either as dict or JSON string by asyncpg."""
    if raw_metadata is None:
        return {}
    if isinstance(raw_metadata, dict):
        return raw_metadata
    if isinstance(raw_metadata, str):
        parsed = json.loads(raw_metadata)
        return parsed if isinstance(parsed, dict) else {}
    return dict(raw_metadata)


@asynccontextmanager
async def _optional_transaction(conn: Any) -> AsyncIterator[bool]:
    """Enter an asyncpg transaction when supported, skipping gracefully on simple test mocks."""
    tx_factory = getattr(conn, "transaction", None)
    if not callable(tx_factory):
        yield False
        return
    tx_ctx = tx_factory()
    enter_fn = getattr(tx_ctx, "__aenter__", None)
    exit_fn = getattr(tx_ctx, "__aexit__", None)
    is_async_ctx = (
        callable(enter_fn)
        and callable(exit_fn)
        and (
            inspect.iscoroutinefunction(enter_fn)
            or inspect.iscoroutinefunction(getattr(enter_fn, "__func__", None))
            or type(enter_fn).__name__ == "AsyncMock"
        )
    )
    if not is_async_ctx:
        yield False
        return
    async with tx_ctx:
        yield True


async def _enable_relaxed_hnsw_scan(conn: Any) -> None:
    """Apply pgvector >= 0.8 HNSW iterative scan inside a savepoint with safe fallback."""
    execute_fn = getattr(conn, "execute", None)
    if not callable(execute_fn):
        return
    if not (
        inspect.iscoroutinefunction(execute_fn)
        or inspect.iscoroutinefunction(getattr(execute_fn, "__func__", None))
        or type(execute_fn).__name__ == "AsyncMock"
    ):
        return
    try:
        async with _optional_transaction(conn):
            res = execute_fn(SET_HNSW_ITERATIVE_SCAN_SQL)
            if inspect.isawaitable(res):
                await res
    except asyncpg.PostgresError as exc:
        logger.debug(
            "Skipping hnsw.iterative_scan setting (unsupported by server): %s",
            type(exc).__name__,
        )


class HybridRetriever:
    """Execute hybrid vector + full-text RRF search against PostgreSQL runbook_chunks."""

    def __init__(
        self,
        pool: asyncpg.Pool,
        embedding_client: GeminiEmbeddingClient | None = None,
    ) -> None:
        self._pool = pool
        self._embedding_client = embedding_client

    async def search(
        self,
        query_text: str,
        query_embedding: Sequence[float] | None = None,
        *,
        top_k: int = 5,
        candidate_limit: int | None = None,
        rrf_k: int = DEFAULT_RRF_K,
        service_filter: str | None = None,
    ) -> list[RetrievedChunk]:
        """Run single-query CTE hybrid search and return top-k RRF-ranked chunks."""
        cleaned_query = query_text.strip()
        if not cleaned_query:
            msg = "query_text must not be empty."
            raise ValueError(msg)
        if top_k < 1:
            msg = f"top_k must be >= 1, got {top_k}"
            raise ValueError(msg)
        if rrf_k < 1:
            msg = f"rrf_k must be >= 1, got {rrf_k}"
            raise ValueError(msg)

        if query_embedding is None:
            if self._embedding_client is None:
                msg = "Either query_embedding or embedding_client must be provided."
                raise ValueError(msg)
            vector = await self._embedding_client.embed_text(
                cleaned_query,
                task_type="RETRIEVAL_QUERY",
            )
        else:
            vector = [float(v) for v in query_embedding]

        per_leg_limit = candidate_limit or max(top_k * 4, 20)
        fts_query = build_or_tsquery(cleaned_query)
        async with self._pool.acquire(timeout=5.0) as conn:
            async with _optional_transaction(conn) as in_tx:
                if in_tx:
                    await _enable_relaxed_hnsw_scan(conn)
                rows = await conn.fetch(
                    HYBRID_SEARCH_SQL,
                    vector,
                    fts_query,
                    per_leg_limit,
                    top_k,
                    rrf_k,
                    service_filter,
                )

        return [
            RetrievedChunk(
                id=row["id"],
                source_path=row["source_path"],
                title=row["title"],
                section=row["section"],
                chunk_index=int(row["chunk_index"]),
                service_tags=list(row["service_tags"] or []),
                content=row["content"],
                metadata=_decode_metadata(row["metadata"]),
                rrf_score=float(row["rrf_score"]),
                vec_rank=int(row["vec_rank"]) if row["vec_rank"] is not None else None,
                fts_rank=int(row["fts_rank"]) if row["fts_rank"] is not None else None,
                cosine_similarity=(
                    float(row["cosine_similarity"])
                    if row["cosine_similarity"] is not None
                    else None
                ),
                fts_score=float(row["fts_score"]) if row["fts_score"] is not None else None,
            )
            for row in rows
        ]
