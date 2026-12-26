"""Seed Markdown operational runbooks into PostgreSQL `runbook_chunks`."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg

from backend.app.config import get_settings
from backend.app.services.embeddings import GeminiEmbeddingClient
from backend.db.pool import close_db_pool, create_db_pool

DEFAULT_RUNBOOKS_DIR = Path(__file__).resolve().parents[1] / "data" / "runbooks"

UPSERT_RUNBOOK_CHUNK_SQL = """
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
VALUES ($1, $2, $3, $4, $5::text[], $6, $7, $8::jsonb)
ON CONFLICT (source_path, chunk_index)
DO UPDATE SET
    title = EXCLUDED.title,
    section = EXCLUDED.section,
    service_tags = EXCLUDED.service_tags,
    content = EXCLUDED.content,
    embedding = COALESCE(EXCLUDED.embedding, runbook_chunks.embedding),
    metadata = EXCLUDED.metadata;
"""


@dataclass(frozen=True)
class RunbookChunkPayload:
    """Parsed runbook section ready for embedding and DB upsert."""

    source_path: str
    title: str
    section: str
    chunk_index: int
    service_tags: list[str]
    content: str
    metadata: dict[str, Any]


def parse_runbook_markdown(
    path: Path,
    *,
    source_prefix: str = "runbooks",
) -> list[RunbookChunkPayload]:
    """Parse a Markdown ops runbook into deterministic section chunks."""
    raw_text = path.read_text(encoding="utf-8")
    lines = raw_text.splitlines()

    title = path.stem.replace("_", " ").title()
    service_tags: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    current_section: str | None = None
    current_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("# ") and not sections and current_section is None:
            title = stripped[2:].strip()
            continue
        if stripped.lower().startswith("services:") and current_section is None:
            raw_tags = stripped.split(":", 1)[1]
            service_tags = [tag.strip() for tag in raw_tags.split(",") if tag.strip()]
            continue
        if stripped.startswith("## "):
            if current_section is not None and any(item.strip() for item in current_lines):
                sections.append((current_section, current_lines))
            current_section = stripped[3:].strip()
            current_lines = []
            continue
        if current_section is not None:
            current_lines.append(line)

    if current_section is not None and any(item.strip() for item in current_lines):
        sections.append((current_section, current_lines))

    if not sections and raw_text.strip():
        sections.append(("Overview", lines))

    source_path = f"{source_prefix}/{path.name}"
    chunks: list[RunbookChunkPayload] = []
    for idx, (section_name, body_lines) in enumerate(sections):
        body = "\n".join(body_lines).strip()
        chunks.append(
            RunbookChunkPayload(
                source_path=source_path,
                title=title,
                section=section_name,
                chunk_index=idx,
                service_tags=service_tags,
                content=body,
                metadata={
                    "filename": path.name,
                    "heading": section_name,
                    "service_tags": service_tags,
                },
            )
        )
    return chunks


def load_runbooks_from_dir(runbooks_dir: Path = DEFAULT_RUNBOOKS_DIR) -> list[RunbookChunkPayload]:
    """Load and chunk all Markdown runbooks sorted deterministically by filename."""
    if not runbooks_dir.exists():
        msg = f"Runbooks directory does not exist: {runbooks_dir}"
        raise FileNotFoundError(msg)
    chunks: list[RunbookChunkPayload] = []
    for md_path in sorted(runbooks_dir.glob("*.md")):
        chunks.extend(parse_runbook_markdown(md_path))
    return chunks


async def seed_runbook_chunks(
    pool: asyncpg.Pool,
    chunks: Sequence[RunbookChunkPayload],
    embedding_client: GeminiEmbeddingClient | None = None,
) -> int:
    """Embed (unless skipped) and upsert runbook chunks idempotently into PostgreSQL."""
    if not chunks:
        return 0

    vectors: list[list[float] | None]
    if embedding_client is not None:
        texts = [
            (
                f"{chunk.title}\nSection: {chunk.section}\n"
                f"Tags: {', '.join(chunk.service_tags)}\n\n{chunk.content}"
            )
            for chunk in chunks
        ]
        computed = await embedding_client.embed_batch(texts, task_type="RETRIEVAL_DOCUMENT")
        vectors = list(computed)
    else:
        vectors = [None] * len(chunks)

    records = [
        (
            chunk.source_path,
            chunk.title,
            chunk.section,
            chunk.chunk_index,
            chunk.service_tags,
            chunk.content,
            vector,
            json.dumps(chunk.metadata),
        )
        for chunk, vector in zip(chunks, vectors, strict=True)
    ]

    async with pool.acquire() as conn, conn.transaction():
        await conn.executemany(UPSERT_RUNBOOK_CHUNK_SQL, records)
    return len(records)


async def _run_cli(runbooks_dir: Path, skip_embeddings: bool) -> int:
    settings = get_settings()
    chunks = load_runbooks_from_dir(runbooks_dir)
    embedding_client = None if skip_embeddings else GeminiEmbeddingClient.from_settings(settings)
    pool = await create_db_pool(settings)
    try:
        count = await seed_runbook_chunks(pool, chunks, embedding_client=embedding_client)
        print(f"Seeded {count} runbook chunk(s) from {runbooks_dir}")
    finally:
        await close_db_pool(pool)
    return 0


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Seed Markdown ops runbooks into PostgreSQL.")
    parser.add_argument(
        "--dir",
        type=Path,
        default=DEFAULT_RUNBOOKS_DIR,
        help="Directory containing Markdown runbooks.",
    )
    parser.add_argument(
        "--skip-embeddings",
        action="store_true",
        help="Seed chunk text and tsvector only (leave embedding NULL for later backfill).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for seeding runbooks."""
    args = _parse_args(argv)
    try:
        return asyncio.run(_run_cli(args.dir, args.skip_embeddings))
    except Exception as exc:
        print(f"Error seeding runbooks: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
