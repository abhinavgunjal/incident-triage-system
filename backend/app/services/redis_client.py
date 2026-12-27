"""Async Redis queue client wrapper for triage job queuing."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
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

    def stream_key(self, incident_id: UUID | str) -> str:
        """Return the Redis Stream key for resumable incident SSE events."""
        return f"{self._key_prefix}:stream:{incident_id}"

    async def append_stream_event(
        self,
        incident_id: UUID | str,
        event_type: str,
        payload: dict[str, Any],
        *,
        maxlen: int = 200,
        ttl_seconds: int = 3600,
    ) -> str | None:
        """Append an SSE event to Redis Streams with bounded length and TTL (fail-open)."""
        key = self.stream_key(incident_id)
        try:
            encoded = json.dumps(payload, default=str)
            entry_id = await self._client.xadd(
                key,
                {"event": event_type, "data": encoded},
                maxlen=maxlen,
                approximate=True,
            )
            await self._client.expire(key, ttl_seconds)
            return entry_id.decode("utf-8") if isinstance(entry_id, bytes) else str(entry_id)
        except Exception as exc:
            logger.warning("Redis XADD failed open (%s) for key=%s", type(exc).__name__, key)
            return None

    async def read_stream_events(
        self,
        incident_id: UUID | str,
        *,
        last_id: str = "0-0",
        count: int = 100,
    ) -> list[dict[str, Any]]:
        """Read missed Redis Stream events strictly after `last_id` (fail-open)."""
        key = self.stream_key(incident_id)
        min_id = "-" if last_id in {"", "0", "0-0"} else f"({last_id}"
        try:
            entries = await self._client.xrange(key, min=min_id, max="+", count=count)
        except Exception as exc:
            logger.warning("Redis XRANGE failed open (%s) for key=%s", type(exc).__name__, key)
            return []

        events: list[dict[str, Any]] = []
        for entry_id, raw_fields in entries or ():
            fields = raw_fields if isinstance(raw_fields, dict) else dict(raw_fields)
            raw_event = fields.get("event") or fields.get(b"event") or "message"
            raw_data = fields.get("data") or fields.get(b"data") or "{}"
            evt_str = raw_event.decode("utf-8") if isinstance(raw_event, bytes) else str(raw_event)
            data_str = raw_data.decode("utf-8") if isinstance(raw_data, bytes) else str(raw_data)
            try:
                parsed_data = json.loads(data_str)
            except json.JSONDecodeError:
                parsed_data = {}
            entry_str = (
                entry_id.decode("utf-8") if isinstance(entry_id, bytes) else str(entry_id)
            )
            events.append(
                {
                    "id": entry_str,
                    "event": evt_str,
                    "data": parsed_data if isinstance(parsed_data, dict) else {},
                }
            )
        return events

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

    def daily_token_key(self) -> str:
        """Return the Redis key used for UTC daily token usage tracking."""
        day_str = datetime.now(UTC).date().isoformat()
        return f"{self._key_prefix}:tokens:daily:{day_str}"

    async def check_daily_token_budget(self, *, budget: int) -> tuple[bool, int]:
        """Check whether daily token consumption stays below configured DAILY_TOKEN_BUDGET."""
        if budget <= 0:
            return True, 0
        key = self.daily_token_key()
        try:
            raw_val = await self._client.get(key)
            used = int(raw_val) if raw_val is not None else 0
        except Exception as exc:
            logger.warning(
                "Redis daily token budget check failed open (%s)",
                type(exc).__name__,
            )
            return True, 0

        now = datetime.now(UTC)
        seconds_left = max(
            1,
            86400 - (now.hour * 3600 + now.minute * 60 + now.second),
        )
        return used < budget, seconds_left

    async def record_daily_tokens(self, *, tokens: int, budget: int) -> int | None:
        """Increment daily UTC token counter by `tokens` with 86400s TTL (fail-open)."""
        if budget <= 0 or tokens <= 0:
            return None
        key = self.daily_token_key()
        try:
            new_total = int(await self._client.incrby(key, int(tokens)))
            await self._client.expire(key, 86400)
            return new_total
        except Exception as exc:
            logger.warning("Redis daily token increment failed open (%s)", type(exc).__name__)
            return None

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
