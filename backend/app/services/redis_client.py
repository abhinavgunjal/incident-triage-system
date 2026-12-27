"""Async Redis queue client wrapper for triage job queuing."""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from uuid import UUID

import redis.asyncio as redis_async
from fastapi import Request

from backend.app.config import Settings

logger = logging.getLogger(__name__)


class RedisQueueClient:
    """Async Redis client for FIFO triage incident queueing and health checks."""

    def __init__(self, client: redis_async.Redis, key_prefix: str = "triage") -> None:
        self._client = client
        self._key_prefix = key_prefix

    @classmethod
    def from_settings(cls, settings: Settings) -> RedisQueueClient:
        """Create a RedisQueueClient from application settings (supports rediss:// TLS)."""
        url = settings.require_redis_url()
        client = redis_async.from_url(
            url,
            decode_responses=True,
            socket_connect_timeout=3.0,
            socket_timeout=3.0,
            health_check_interval=30,
        )
        return cls(client=client, key_prefix=settings.redis_key_prefix)

    @property
    def queue_key(self) -> str:
        """Return the Redis list key used for pending triage incident IDs."""
        return f"{self._key_prefix}:triage_queue"

    async def enqueue_incident(self, incident_id: UUID | str) -> int:
        """Push a single incident ID onto the tail of the triage queue."""
        return int(await self._client.rpush(self.queue_key, str(incident_id)))

    async def enqueue_incidents(self, incident_ids: Sequence[UUID | str]) -> int:
        """Push multiple unique incident IDs onto the triage queue in one command."""
        unique_ids = list(dict.fromkeys(str(item) for item in incident_ids))
        if not unique_ids:
            return 0
        return int(await self._client.rpush(self.queue_key, *unique_ids))

    async def check_rate_limit(
        self,
        *,
        bucket: str,
        limit: int,
        window_seconds: int = 60,
    ) -> tuple[bool, int]:
        """Apply fixed-window counter check (1-2 Redis commands per write request)."""
        window_id = int(time.time() // window_seconds)
        key = f"{self._key_prefix}:ratelimit:{bucket}:{window_id}"
        count = int(await self._client.incr(key))
        if count == 1:
            await self._client.expire(key, window_seconds + 1)
        retry_after = max(1, window_seconds - int(time.time() % window_seconds))
        return count <= limit, retry_after

    async def ping(self) -> bool:
        """Return True if Redis responds to PING, False on connection error."""
        try:
            return bool(await self._client.ping())
        except Exception as exc:
            logger.warning("Redis health probe failed: %s", type(exc).__name__)
            return False

    async def close(self) -> None:
        """Close the underlying async Redis client and connection pool."""
        await self._client.aclose()


def get_redis_client(request: Request) -> RedisQueueClient:
    """FastAPI dependency returning the app-level RedisQueueClient."""
    client: RedisQueueClient | None = getattr(request.app.state, "redis_client", None)
    if client is None:
        msg = "Redis queue client is not initialized."
        raise RuntimeError(msg)
    return client
