"""Observability and closed-loop human accuracy metrics endpoint."""

from __future__ import annotations

from typing import Annotated, Any

import asyncpg
from fastapi import APIRouter, Depends, Request

from backend.app.config import Settings
from backend.app.models.triage import MetricsOverviewResponse, ServiceAccuracyMetric
from backend.app.observability.cost import estimate_run_cost_usd
from backend.db.pool import get_db_pool

router = APIRouter(tags=["metrics"])

SELECT_METRICS_OVERVIEW_SQL = """
WITH incident_stats AS (
    SELECT COUNT(*)::int AS total_incidents
    FROM incidents
),
run_stats AS (
    SELECT
        COUNT(*)::int AS total_runs,
        COUNT(*) FILTER (WHERE status = 'completed')::int AS completed_runs,
        COUNT(*) FILTER (WHERE status = 'escalated')::int AS escalated_runs,
        COUNT(*) FILTER (WHERE status = 'timed_out')::int AS timed_out_runs,
        COALESCE(AVG(tool_calls_count), 0.0)::float AS avg_mcp_tool_calls,
        PERCENTILE_CONT(0.50) WITHIN GROUP (ORDER BY latency_ms)
            FILTER (WHERE latency_ms IS NOT NULL) AS median_latency_ms,
        PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY latency_ms)
            FILTER (WHERE latency_ms IS NOT NULL) AS p95_latency_ms,
        COUNT(*) FILTER (WHERE human_verdict IS NOT NULL)::int AS verdicts_total,
        COUNT(*) FILTER (WHERE human_verdict = 'confirmed')::int AS verdicts_confirmed,
        COUNT(*) FILTER (WHERE human_verdict = 'overridden')::int AS verdicts_overridden,
        COALESCE(SUM(COALESCE(input_tokens, 0)), 0)::bigint AS total_input_tokens,
        COALESCE(SUM(COALESCE(output_tokens, 0)), 0)::bigint AS total_output_tokens
    FROM triage_runs
)
SELECT
    incident_stats.total_incidents,
    run_stats.total_runs,
    run_stats.completed_runs,
    run_stats.escalated_runs,
    run_stats.timed_out_runs,
    run_stats.avg_mcp_tool_calls,
    run_stats.median_latency_ms,
    run_stats.p95_latency_ms,
    run_stats.verdicts_total,
    run_stats.verdicts_confirmed,
    run_stats.verdicts_overridden,
    run_stats.total_input_tokens,
    run_stats.total_output_tokens
FROM incident_stats, run_stats;
"""

SELECT_SERVICE_ACCURACY_SQL = """
SELECT
    i.service AS service,
    COUNT(tr.id)::int AS runs,
    COUNT(tr.id) FILTER (WHERE tr.human_verdict = 'confirmed')::int AS confirmed,
    COUNT(tr.id) FILTER (WHERE tr.human_verdict = 'overridden')::int AS overridden
FROM triage_runs AS tr
JOIN incidents AS i ON i.id = tr.incident_id
GROUP BY i.service
ORDER BY runs DESC, i.service ASC
LIMIT 50;
"""


def _col(row: Any, key: str, default: Any = None) -> Any:
    """Safely read scalar keys across asyncpg.Record and test dict mocks."""
    if row is None:
        return default
    return row[key] if key in row else default


def _accuracy_pct(confirmed: int, total_verdicts: int) -> float | None:
    if total_verdicts <= 0:
        return None
    return round((confirmed / total_verdicts) * 100.0, 2)


@router.get(
    "/metrics/overview",
    response_model=MetricsOverviewResponse,
    responses={
        503: {"description": "Database temporarily unavailable."},
    },
)
async def get_metrics_overview(
    request: Request,
    pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
) -> MetricsOverviewResponse:
    """Return bounded aggregate triage latency, closed-loop verdict accuracy, and token costs."""
    async with pool.acquire(timeout=5.0) as conn:
        overview_row = await conn.fetchrow(SELECT_METRICS_OVERVIEW_SQL)
        service_rows = await conn.fetch(SELECT_SERVICE_ACCURACY_SQL)

    settings: Settings | None = getattr(request.app.state, "settings", None)
    model_name = settings.llm_model if settings is not None else None

    total_incidents = int(_col(overview_row, "total_incidents", 0) or 0)
    total_runs = int(_col(overview_row, "total_runs", 0) or 0)
    completed_runs = int(_col(overview_row, "completed_runs", 0) or 0)
    escalated_runs = int(_col(overview_row, "escalated_runs", 0) or 0)
    timed_out_runs = int(_col(overview_row, "timed_out_runs", 0) or 0)
    avg_mcp_tool_calls = round(float(_col(overview_row, "avg_mcp_tool_calls", 0.0) or 0.0), 2)

    raw_median = _col(overview_row, "median_latency_ms")
    raw_p95 = _col(overview_row, "p95_latency_ms")
    median_latency_ms = round(float(raw_median), 1) if raw_median is not None else None
    p95_latency_ms = round(float(raw_p95), 1) if raw_p95 is not None else None

    verdicts_total = int(_col(overview_row, "verdicts_total", 0) or 0)
    verdicts_confirmed = int(_col(overview_row, "verdicts_confirmed", 0) or 0)
    verdicts_overridden = int(_col(overview_row, "verdicts_overridden", 0) or 0)
    confirmed_accuracy_pct = _accuracy_pct(verdicts_confirmed, verdicts_total)

    total_input_tokens = int(_col(overview_row, "total_input_tokens", 0) or 0)
    total_output_tokens = int(_col(overview_row, "total_output_tokens", 0) or 0)
    avg_tokens_per_run = (
        round((total_input_tokens + total_output_tokens) / total_runs, 1)
        if total_runs > 0
        else 0.0
    )
    estimated_total_cost_usd = estimate_run_cost_usd(
        model_name,
        total_input_tokens,
        total_output_tokens,
    )
    estimated_avg_cost_usd = (
        round(estimated_total_cost_usd / total_runs, 6) if total_runs > 0 else 0.0
    )

    by_service = []
    for row in service_rows:
        confirmed = int(row["confirmed"] or 0)
        overridden = int(row["overridden"] or 0)
        by_service.append(
            ServiceAccuracyMetric(
                service=str(row["service"]),
                runs=int(row["runs"] or 0),
                confirmed=confirmed,
                overridden=overridden,
                accuracy_pct=_accuracy_pct(confirmed, confirmed + overridden),
            )
        )

    return MetricsOverviewResponse(
        total_incidents=total_incidents,
        total_runs=total_runs,
        completed_runs=completed_runs,
        escalated_runs=escalated_runs,
        timed_out_runs=timed_out_runs,
        median_latency_ms=median_latency_ms,
        p95_latency_ms=p95_latency_ms,
        avg_mcp_tool_calls=avg_mcp_tool_calls,
        verdicts_total=verdicts_total,
        verdicts_confirmed=verdicts_confirmed,
        verdicts_overridden=verdicts_overridden,
        confirmed_accuracy_pct=confirmed_accuracy_pct,
        total_input_tokens=total_input_tokens,
        total_output_tokens=total_output_tokens,
        avg_tokens_per_run=avg_tokens_per_run,
        estimated_total_cost_usd=estimated_total_cost_usd,
        estimated_avg_cost_usd=estimated_avg_cost_usd,
        by_service=by_service,
    )
