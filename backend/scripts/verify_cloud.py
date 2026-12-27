"""Cloud connectivity and schema readiness check for Neon, Upstash Redis, and Gemini."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from google import genai
from google.genai import types

from backend.app.config import Settings, get_settings
from backend.app.services.embeddings import GeminiEmbeddingClient, build_gemini_http_options
from backend.app.services.redis_client import RedisQueueClient
from backend.db.pool import close_db_pool, create_db_pool

REQUIRED_TABLES = ("incidents", "log_events", "runbook_chunks", "triage_runs")


@dataclass(frozen=True)
class CloudCheckItem:
    """Single dependency check outcome without secret exposure."""

    name: str
    passed: bool
    detail: str


async def verify_postgres(settings: Settings) -> CloudCheckItem:
    """Verify Neon Postgres pgvector extension, 4 tables, and runbook chunks."""
    pool = None
    try:
        pool = await create_db_pool(settings)
        async with pool.acquire(timeout=5.0) as conn:
            has_vector = await conn.fetchval(
                "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector');"
            )
            if not has_vector:
                return CloudCheckItem("postgres", False, "pgvector extension is missing")

            missing_tables: list[str] = []
            for table in REQUIRED_TABLES:
                reg = await conn.fetchval("SELECT to_regclass($1);", table)
                if reg is None:
                    missing_tables.append(table)
            if missing_tables:
                return CloudCheckItem(
                    "postgres",
                    False,
                    f"Missing table(s): {', '.join(missing_tables)}",
                )

            total_chunks = int(await conn.fetchval("SELECT COUNT(*) FROM runbook_chunks;") or 0)
            embedded_chunks = int(
                await conn.fetchval(
                    "SELECT COUNT(*) FROM runbook_chunks WHERE embedding IS NOT NULL;"
                )
                or 0
            )
        return CloudCheckItem(
            "postgres",
            True,
            f"vector=ok, tables=4/4, runbook_chunks={total_chunks} (embedded={embedded_chunks})",
        )
    except Exception as exc:
        return CloudCheckItem("postgres", False, f"PostgreSQL check failed: {type(exc).__name__}")
    finally:
        await close_db_pool(pool)


async def verify_redis(settings: Settings) -> CloudCheckItem:
    """Verify Upstash Redis TLS connectivity via PING."""
    client: RedisQueueClient | None = None
    try:
        client = RedisQueueClient.from_settings(settings)
        ok = await client.ping()
        return CloudCheckItem(
            "redis",
            ok,
            "PING=PONG" if ok else "PING failed",
        )
    except Exception as exc:
        return CloudCheckItem("redis", False, f"Redis check failed: {type(exc).__name__}")
    finally:
        if client is not None:
            await client.close()


async def verify_gemini(settings: Settings) -> CloudCheckItem:
    """Verify Gemini embedding (768 dims) and flash generation reachability."""
    client: genai.Client | None = None
    try:
        api_key = settings.require_gemini_api_key()
        client = genai.Client(
            api_key=api_key,
            http_options=build_gemini_http_options(settings.agent_node_timeout_seconds),
        )
        embedder = GeminiEmbeddingClient(
            model=settings.embedding_model,
            output_dimensionality=settings.embedding_dim,
            timeout_seconds=float(settings.agent_node_timeout_seconds),
            client=client,
        )
        vec = await embedder.embed_text("cloud verification check", task_type="RETRIEVAL_QUERY")
        resp = await asyncio.wait_for(
            client.aio.models.generate_content(
                model=settings.llm_model,
                contents="Reply with the single word OK.",
                config=types.GenerateContentConfig(temperature=0.0, max_output_tokens=8),
            ),
            timeout=float(settings.agent_node_timeout_seconds),
        )
        text = (getattr(resp, "text", "") or "").strip()
        return CloudCheckItem(
            "gemini",
            len(vec) == settings.embedding_dim and bool(text),
            f"embedding_dim={len(vec)}, model={settings.llm_model}, reply_len={len(text)}",
        )
    except Exception as exc:
        return CloudCheckItem("gemini", False, f"Gemini check failed: {type(exc).__name__}")
    finally:
        if client is not None:
            await client.aio.aclose()
            client.close()


async def run_cloud_checks(settings: Settings) -> list[CloudCheckItem]:
    """Run all cloud readiness checks concurrently."""
    return list(
        await asyncio.gather(
            verify_postgres(settings),
            verify_redis(settings),
            verify_gemini(settings),
        )
    )


def main() -> int:
    """CLI entrypoint for cloud infrastructure verification."""
    settings = get_settings()
    results = asyncio.run(run_cloud_checks(settings))
    all_passed = True
    for item in results:
        status_label = "PASS" if item.passed else "FAIL"
        print(f"[{status_label}] {item.name}: {item.detail}")
        if not item.passed:
            all_passed = False
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
