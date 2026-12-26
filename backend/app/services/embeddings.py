"""Async Google Gemini embedding client (gemini-embedding-001, 768 dimensions)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

from google import genai
from google.genai import types

from backend.app.config import Settings

DEFAULT_EMBEDDING_MODEL = "gemini-embedding-001"
DEFAULT_EMBEDDING_DIM = 768


class GeminiEmbeddingClient:
    """Async wrapper around google-genai embedding generation with explicit dimension sizing."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = DEFAULT_EMBEDDING_MODEL,
        output_dimensionality: int = DEFAULT_EMBEDDING_DIM,
        timeout_seconds: float = 15.0,
        client: Any | None = None,
    ) -> None:
        if client is None:
            if not api_key or not api_key.strip():
                msg = "GEMINI_API_KEY is required when no prebuilt client is provided."
                raise ValueError(msg)
            self._client: Any = genai.Client(api_key=api_key.strip())
        else:
            self._client = client
        self._model = model
        self._dim = output_dimensionality
        self._timeout_seconds = timeout_seconds

    @classmethod
    def from_settings(cls, settings: Settings) -> GeminiEmbeddingClient:
        """Instantiate an embedding client from typed Settings."""
        return cls(
            api_key=settings.require_gemini_api_key(),
            model=settings.embedding_model,
            output_dimensionality=settings.embedding_dim,
            timeout_seconds=float(settings.agent_node_timeout_seconds),
        )

    @property
    def output_dimensionality(self) -> int:
        """Return configured vector dimension (768 by default)."""
        return self._dim

    def _validate_vectors(
        self,
        embeddings: Sequence[Any],
        expected_count: int,
    ) -> list[list[float]]:
        """Validate returned embedding count and vector dimensionality."""
        if len(embeddings) != expected_count:
            msg = f"Expected {expected_count} embedding vector(s), received {len(embeddings)}"
            raise ValueError(msg)
        vectors: list[list[float]] = []
        for idx, item in enumerate(embeddings):
            values = [float(v) for v in item.values]
            if len(values) != self._dim:
                msg = (
                    f"Embedding vector {idx} has dimension {len(values)}, "
                    f"expected {self._dim} to match VECTOR({self._dim})"
                )
                raise ValueError(msg)
            vectors.append(values)
        return vectors

    async def embed_text(self, text: str, *, task_type: str = "RETRIEVAL_QUERY") -> list[float]:
        """Embed a single text string with explicit output_dimensionality=768."""
        cleaned = text.strip()
        if not cleaned:
            msg = "Cannot embed empty text."
            raise ValueError(msg)
        vectors = await self.embed_batch([cleaned], task_type=task_type, batch_size=1)
        return vectors[0]

    async def embed_batch(
        self,
        texts: Sequence[str],
        *,
        task_type: str = "RETRIEVAL_DOCUMENT",
        batch_size: int = 32,
    ) -> list[list[float]]:
        """Embed a sequence of texts in bounded batches with explicit output_dimensionality."""
        if not texts:
            return []
        if batch_size < 1:
            msg = f"batch_size must be >= 1, got {batch_size}"
            raise ValueError(msg)

        results: list[list[float]] = []
        config = types.EmbedContentConfig(
            output_dimensionality=self._dim,
            task_type=task_type,
        )
        for start in range(0, len(texts), batch_size):
            chunk = [item.strip() for item in texts[start : start + batch_size]]
            if any(not item for item in chunk):
                msg = "Cannot embed empty text items in batch."
                raise ValueError(msg)
            response = await asyncio.wait_for(
                self._client.aio.models.embed_content(
                    model=self._model,
                    contents=chunk,
                    config=config,
                ),
                timeout=self._timeout_seconds,
            )
            results.extend(self._validate_vectors(response.embeddings or [], len(chunk)))
        return results
