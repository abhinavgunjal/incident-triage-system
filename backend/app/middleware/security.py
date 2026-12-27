"""Pure-ASGI security response headers and fixed-window Redis write rate limiting."""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import MutableMapping
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.app.services.redis_client import RedisQueueClient, get_redis_client

logger = logging.getLogger(__name__)

SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
)


def _match_rate_limit_bucket(method: str, path: str) -> str | None:
    """Return bucket name for rate-limited POST write routes, or None."""
    if method != "POST":
        return None
    if path == "/api/v1/logs/ingest":
        return "ingest"
    if path == "/api/v1/webhooks/alertmanager":
        return "webhook"
    if path.startswith("/api/v1/simulate/"):
        return "simulate"
    return None


def _extract_client_ip(scope: Scope) -> str:
    """Extract first X-Forwarded-For IP or fallback client host for rate-limit bucketing."""
    for header_name, header_val in scope.get("headers") or ():
        if header_name.lower() == b"x-forwarded-for":
            first_hop = header_val.decode("latin-1", errors="ignore").split(",", 1)[0].strip()
            if first_hop:
                return first_hop[:64]
    client = scope.get("client")
    if client and isinstance(client, tuple) and client[0]:
        return str(client[0])[:64]
    return "unknown"


def _resolve_redis_client(app: Any) -> RedisQueueClient | None:
    """Resolve Redis client honoring FastAPI dependency overrides for unit tests."""
    if app is None:
        return None
    overrides = getattr(app, "dependency_overrides", None)
    if isinstance(overrides, dict) and get_redis_client in overrides:
        provider = overrides[get_redis_client]
        try:
            candidate = provider()
            return candidate  # type: ignore[no-any-return]
        except Exception:
            return None
    state = getattr(app, "state", None)
    return getattr(state, "redis_client", None)


class SecurityHeadersMiddleware:
    """Inject standard security response headers on all HTTP responses without buffering SSE."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        async def send_with_security_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw_headers: list[tuple[bytes, bytes]] = list(message.get("headers", []))
                existing = {name.lower() for name, _ in raw_headers}
                for key, val in SECURITY_HEADERS:
                    if key not in existing:
                        raw_headers.append((key, val))
                mutable: MutableMapping[str, Any] = message
                mutable["headers"] = raw_headers
            await send(message)

        await self._app(scope, receive, send_with_security_headers)


class WriteRateLimitMiddleware:
    """Fixed-window Redis rate limiter on write endpoints with fail-open degradation."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        bucket_prefix = _match_rate_limit_bucket(method, path)
        if bucket_prefix is None:
            await self._app(scope, receive, send)
            return

        app = scope.get("app")
        state = getattr(app, "state", None)
        settings = getattr(state, "settings", None)
        limit = int(getattr(settings, "rate_limit_per_minute", 20))
        daily_budget = int(getattr(settings, "daily_token_budget", 0))
        redis_client = _resolve_redis_client(app)

        if redis_client is not None:
            if daily_budget > 0:
                budget_fn = getattr(redis_client, "check_daily_token_budget", None)
                if callable(budget_fn):
                    try:
                        maybe_budget = budget_fn(budget=daily_budget)
                        if inspect.isawaitable(maybe_budget):
                            budget_ok, retry_after_budget = await maybe_budget
                            if not budget_ok:
                                await _send_429_response(
                                    send,
                                    retry_after=retry_after_budget,
                                    detail="Daily token budget exceeded. Try again tomorrow.",
                                )
                                return
                    except Exception as exc:
                        logger.warning(
                            "Redis daily budget check failing open (%s) for path=%s",
                            type(exc).__name__,
                            path,
                        )

            check_fn = getattr(redis_client, "check_rate_limit", None)
            if callable(check_fn):
                client_ip = _extract_client_ip(scope)
                bucket = f"{bucket_prefix}:{client_ip}"
                try:
                    maybe_coro = check_fn(bucket=bucket, limit=limit, window_seconds=60)
                    if inspect.isawaitable(maybe_coro):
                        allowed, retry_after = await maybe_coro
                        if not allowed:
                            await _send_429_response(send, retry_after=retry_after)
                            return
                except Exception as exc:
                    logger.warning(
                        "Redis rate limiter failing open (%s) for path=%s",
                        type(exc).__name__,
                        path,
                    )

        await self._app(scope, receive, send)


async def _send_429_response(
    send: Send,
    *,
    retry_after: int,
    detail: str = "Rate limit exceeded. Try again later.",
) -> None:
    """Emit HTTP 429 Too Many Requests with Retry-After header."""
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 429,
            "headers": [
                (b"content-type", b"application/json"),
                (b"retry-after", str(max(1, retry_after)).encode("ascii")),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})
