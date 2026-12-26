"""Unit tests for log normalization and deterministic SHA-256 fingerprinting."""

from __future__ import annotations

import uuid

import pytest

from backend.app.services.fingerprint import (
    compute_fingerprint,
    extract_top_stack_frame,
    normalize_dynamic_tokens,
)


@pytest.mark.unit
def test_100_noisy_duplicate_stack_traces_collapse_to_one_fingerprint() -> None:
    fingerprints: set[str] = set()

    for i in range(100):
        trace_uuid = str(uuid.uuid4())
        ts = f"2026-12-26T14:{i // 60:02d}:{i % 60:02d}.{100 + i}Z"
        ip_addr = f"10.24.{i % 250}.{(i * 7) % 250}:5432"
        mem_addr = hex(0x7FFF5FBFF000 + i * 16)
        pid = 40000 + i
        wait_ms = 5000 + i * 3
        line_no = 80 + (i % 5)

        message = (
            f"[{ts}] request {trace_uuid} failed connecting to {ip_addr} "
            f"(pid={pid}, obj={mem_addr}) after {wait_ms}ms for user_id={10000 + i}"
        )
        stack_trace = (
            "Traceback (most recent call last):\n"
            f'  File "/srv/checkout/handlers/order.py", line {40 + i}, in create_order\n'
            "    return await repo.save(order)\n"
            f'  File "/srv/checkout/db/pool.py", line {line_no}, in acquire_conn\n'
            f"    raise TimeoutError('pool exhausted at {mem_addr}')"
        )

        fp = compute_fingerprint(
            service="checkout-api",
            environment="production",
            error_type="PoolTimeoutError",
            message=message,
            stack_trace=stack_trace,
        )
        assert len(fp) == 64
        fingerprints.add(fp)

    assert len(fingerprints) == 1


@pytest.mark.unit
def test_distinct_errors_services_or_frames_produce_distinct_fingerprints() -> None:
    base_kwargs = {
        "service": "checkout-api",
        "environment": "production",
        "error_type": "PoolTimeoutError",
        "message": "Failed to acquire connection from pg-prod-01.internal within 5000ms",
        "stack_trace": 'File "/srv/checkout/db/pool.py", line 84, in acquire_conn',
    }
    base_fp = compute_fingerprint(**base_kwargs)

    diff_error = compute_fingerprint(**{**base_kwargs, "error_type": "RedisOutOfMemoryError"})
    diff_service = compute_fingerprint(**{**base_kwargs, "service": "payment-worker"})
    diff_env = compute_fingerprint(**{**base_kwargs, "environment": "staging"})
    diff_frame = compute_fingerprint(
        **{
            **base_kwargs,
            "stack_trace": 'File "/srv/checkout/db/migrations.py", line 12, in run_ddl',
        }
    )

    assert len({base_fp, diff_error, diff_service, diff_env, diff_frame}) == 5


@pytest.mark.unit
def test_normalization_preserves_non_python_single_line_trace_and_masks_tokens() -> None:
    raw = (
        "2026-12-26 14:05:09+00:00 uuid=550e8400-e29b-41d4-a716-446655440000 "
        "src=192.168.1.10:8080 ptr=0xdeadbeef req-abcdef123456 latency=412ms"
    )
    normalized = normalize_dynamic_tokens(raw)

    assert "<ts>" in normalized
    assert "<uuid>" in normalized
    assert "<ip>" in normalized
    assert "<addr>" in normalized
    assert "<id>" in normalized
    assert "<num>" in normalized
    assert extract_top_stack_frame(None) == ""
    assert extract_top_stack_frame("edge-proxy: reset stream") == "edge-proxy: reset stream"
