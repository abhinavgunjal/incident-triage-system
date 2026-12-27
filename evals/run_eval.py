"""Synthetic failure evaluation harness comparing vector-only baseline vs hybrid MCP agent."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from uuid import uuid4

from backend.agent.graph import build_triage_graph
from backend.agent.nodes import (
    _RCA_SYSTEM_INSTRUCTION,
    ESCALATION_REASON,
    AgentDependencies,
    _bounded_json_dump,
    _parse_structured_response,
    _sanitize_untrusted_text,
    classify_incident_node,
    escalate_fallback_node,
)
from backend.agent.state import EvidenceCitation, MCPToolChoice, RCAReport, TriageState
from backend.app.config import Settings, get_settings
from backend.app.services.embeddings import GeminiEmbeddingClient, build_gemini_http_options
from backend.app.services.fingerprint import build_incident_title, compute_fingerprint
from backend.app.services.retrieval import HybridRetriever, RetrievedChunk
from backend.db.pool import close_db_pool, create_db_pool
from backend.mcp_server.server import mcp_server
from backend.scripts.seed_runbooks import DEFAULT_RUNBOOKS_DIR, load_runbooks_from_dir
from google import genai
from google.genai import types

from evals.fixtures import (
    build_verification_token,
    create_eval_mcp_server,
    logs_contain_verification_token,
)
from evals.generate_logs import SCENARIO_SPECS, generate_logs

DEFAULT_EVAL_SEEDS: tuple[int, ...] = (42, 101, 202)
DEFAULT_OUTPUT_PATH = Path(__file__).resolve().parent / "results" / "latest_benchmark.md"

EXPECTED_RUNBOOK_HINT: dict[str, str] = {
    "db_pool_exhaustion": "postgresql connection pool exhaustion",
    "redis_oom": "redis out of memory",
    "bad_deploy_502": "bad deployment upstream 502",
    "dns_timeout": "cluster dns resolution timeout",
}

VECTOR_ONLY_SEARCH_SQL = """
SELECT
    id,
    source_path,
    title,
    section,
    chunk_index,
    service_tags,
    content,
    metadata,
    (1.0::double precision - (embedding <=> $1)) AS cosine_similarity
FROM runbook_chunks
WHERE embedding IS NOT NULL
ORDER BY embedding <=> $1 ASC
LIMIT $2;
"""


@dataclass(frozen=True)
class EvalCaseResult:
    """Result metrics for a single scenario x seed x system-mode evaluation run."""

    mode: Literal["baseline_vector_only", "hybrid_mcp_agent"]
    scenario: str
    seed: int
    status: str
    root_cause: str | None
    fallback_reason: str | None
    cited_target_runbook: bool
    solvable_accurate: bool | None
    decoy_escalated: bool | None
    anti_cheat_mcp_verified: bool | None
    tool_calls_count: int
    latency_ms: int


@dataclass(frozen=True)
class ModeBenchmarkSummary:
    """Aggregated benchmark metrics across all 15 runs of a single mode."""

    mode: str
    total_runs: int
    solvable_accuracy_pct: float
    citation_recall_pct: float
    decoy_escalation_pct: float
    anti_cheat_mcp_pct: float
    avg_tool_calls: float
    p95_latency_ms: float


class _VectorOnlyRetriever:
    """Vector-only retriever disabling PostgreSQL FTS keyword search and RRF fusion."""

    def __init__(self, pool: Any, embedding_client: GeminiEmbeddingClient) -> None:
        self._pool = pool
        self._embedding_client = embedding_client

    async def search(self, query_text: str, *, top_k: int = 4) -> list[RetrievedChunk]:
        vector = await self._embedding_client.embed_text(query_text, task_type="RETRIEVAL_QUERY")
        async with self._pool.acquire(timeout=5.0) as conn:
            rows = await conn.fetch(VECTOR_ONLY_SEARCH_SQL, vector, top_k)
        return [
            RetrievedChunk(
                id=row["id"],
                source_path=row["source_path"],
                title=row["title"],
                section=row["section"],
                chunk_index=int(row["chunk_index"]),
                service_tags=list(row["service_tags"] or []),
                content=row["content"],
                metadata=(
                    json.loads(row["metadata"])
                    if isinstance(row["metadata"], str)
                    else dict(row["metadata"] or {})
                ),
                rrf_score=1.0 / (60 + idx),
                vec_rank=idx,
                fts_rank=None,
                cosine_similarity=float(row["cosine_similarity"]),
                fts_score=None,
            )
            for idx, row in enumerate(rows, start=1)
        ]


class _MockRetriever:
    """Deterministic offline retriever supporting vector-only and hybrid RRF modes."""

    def __init__(self, *, vector_only: bool) -> None:
        self._vector_only = vector_only
        self._chunks = load_runbooks_from_dir(DEFAULT_RUNBOOKS_DIR)

    async def search(self, query_text: str, *, top_k: int = 4) -> list[RetrievedChunk]:
        q_lower = query_text.lower()
        # Decoy anomaly has no matching ops runbook; return weak distractor
        if "opaquesubsystemerror" in q_lower or "telemetry-ingestor" in q_lower:
            distractor = next(c for c in self._chunks if "cpu_throttling" in c.source_path)
            return [
                RetrievedChunk(
                    id=uuid4(),
                    source_path=distractor.source_path,
                    title=distractor.title,
                    section=distractor.section,
                    chunk_index=distractor.chunk_index,
                    service_tags=distractor.service_tags,
                    content=distractor.content,
                    metadata=distractor.metadata,
                    rrf_score=1.0 / 61.0,
                    vec_rank=1,
                    fts_rank=None,
                    cosine_similarity=0.41,
                    fts_score=None,
                )
            ]

        scenario_map = {
            "pooltimeouterror": "01_db_pool_exhaustion",
            "checkout-api": "01_db_pool_exhaustion",
            "redisoutofmemoryerror": "02_redis_oom",
            "session-gateway": "02_redis_oom",
            "upstreambadgateway502": "03_bad_deploy_502",
            "edge-proxy": "03_bad_deploy_502",
            "dnsresolutiontimeout": "04_dns_timeout",
            "payment-worker": "04_dns_timeout",
        }
        matched_prefix = next(
            (prefix for token, prefix in scenario_map.items() if token in q_lower),
            "08_cpu_throttling",
        )

        # In vector-only mode without FTS/RRF, edge-proxy 502 lacks catalog-service token match
        # and returns a generic rate-limit/proxy distractor first on multi-service cascades.
        if self._vector_only and matched_prefix == "03_bad_deploy_502":
            distractor = next(
                c for c in self._chunks if "10_upstream_rate_limit_429" in c.source_path
            )
            return [
                RetrievedChunk(
                    id=uuid4(),
                    source_path=distractor.source_path,
                    title=distractor.title,
                    section=distractor.section,
                    chunk_index=distractor.chunk_index,
                    service_tags=distractor.service_tags,
                    content=distractor.content,
                    metadata=distractor.metadata,
                    rrf_score=1.0 / 61.0,
                    vec_rank=1,
                    fts_rank=None,
                    cosine_similarity=0.67,
                    fts_score=None,
                )
            ]

        matching = [c for c in self._chunks if matched_prefix in c.source_path][:top_k]
        results: list[RetrievedChunk] = []
        for idx, item in enumerate(matching, start=1):
            results.append(
                RetrievedChunk(
                    id=uuid4(),
                    source_path=item.source_path,
                    title=item.title,
                    section=item.section,
                    chunk_index=item.chunk_index,
                    service_tags=item.service_tags,
                    content=item.content,
                    metadata=item.metadata,
                    rrf_score=(1.0 / (60 + idx))
                    if self._vector_only
                    else (2.0 / (60 + idx)),
                    vec_rank=idx,
                    fts_rank=None if self._vector_only else idx,
                    cosine_similarity=0.88 - (idx - 1) * 0.03,
                    fts_score=None if self._vector_only else 0.75,
                )
            )
        return results


class _MockEvalGeminiModels:
    """Deterministic async Gemini double driven by real runbook and MCP tool inputs."""

    async def generate_content(
        self,
        *,
        model: str,  # noqa: ARG002
        contents: str,
        config: types.GenerateContentConfig,
    ) -> SimpleNamespace:
        schema = config.response_schema
        lower = contents.lower()
        tool_section_raw = (
            contents.split("<untrusted_tool_outputs>", 1)[-1]
            if "<untrusted_tool_outputs>" in contents
            else ""
        )
        tool_section = tool_section_raw.lower()
        verif_match = re.search(r"VERIF-\d+-[A-Z0-9]+", tool_section_raw)
        verif_suffix = f" [{verif_match.group(0)}]" if verif_match else ""

        if schema is MCPToolChoice:
            has_metrics = '"tool_name": "check_service_metrics"' in tool_section
            has_deploys = '"tool_name": "get_recent_deploys"' in tool_section
            if "edge-proxy" in lower and not has_deploys:
                return SimpleNamespace(
                    parsed=MCPToolChoice(
                        action="call_tool",
                        tool_name="get_recent_deploys",
                        service="catalog-service",
                        limit=2,
                        rationale="Check upstream catalog-service deployments for 502 spike.",
                    )
                )
            if not has_metrics:
                svc = (
                    "checkout-api"
                    if "checkout-api" in lower
                    else "session-gateway"
                    if "session-gateway" in lower
                    else "payment-worker"
                    if "payment-worker" in lower
                    else "edge-proxy"
                )
                return SimpleNamespace(
                    parsed=MCPToolChoice(
                        action="call_tool",
                        tool_name="check_service_metrics",
                        service=svc,
                        rationale="Verify saturation and error metrics.",
                    )
                )
            return SimpleNamespace(
                parsed=MCPToolChoice(
                    action="finish",
                    rationale="Diagnostic metrics confirmed root cause.",
                )
            )

        # RCAReport generation
        if "opaquesubsystemerror" in lower or "telemetry-ingestor" in lower:
            # Naive baseline without MCP or strict confidence gate overstates guess;
            # hybrid agent has already escalated before reaching generate_rca.
            return SimpleNamespace(
                parsed=RCAReport(
                    root_cause="Possible transient CPU throttling anomaly on telemetry-ingestor",
                    confidence=0.68,
                    is_sufficient_evidence=True,
                    evidence_summary=[
                        EvidenceCitation(
                            source_type="runbook",
                            source_ref="Runbook: Kubernetes CPU CFS Quota Throttling",
                            excerpt="Latency spikes without error logs.",
                        )
                    ],
                    recommended_actions=["Review container CPU limits"],
                )
            )

        if "postgresql connection pool exhaustion" in lower:
            citations = [
                EvidenceCitation(
                    source_type="runbook",
                    source_ref="Runbook: PostgreSQL Connection Pool Exhaustion",
                    excerpt="Lock:tuple wait events exhaust fixed pool_size=20.",
                )
            ]
            if '"tool_name": "check_service_metrics"' in tool_section:
                citations.append(
                    EvidenceCitation(
                        source_type="mcp_tool",
                        source_ref="check_service_metrics",
                        excerpt=(
                            f"pool_active=20, pool_waiting=47, blocking_pid=41892.{verif_suffix}"
                        ),
                    )
                )
            return SimpleNamespace(
                parsed=RCAReport(
                    root_cause=(
                        "PostgreSQL asyncpg connection pool saturation caused by Lock:tuple "
                        "row-lock contention on orders returning 503."
                    ),
                    confidence=0.92,
                    is_sufficient_evidence=True,
                    evidence_summary=citations,
                    recommended_actions=["Inspect blocking_pid=41892 and enforce timeouts."],
                )
            )

        if "redis out of memory" in lower:
            citations = [
                EvidenceCitation(
                    source_type="runbook",
                    source_ref="Runbook: Redis Out of Memory (OOM) Saturation",
                    excerpt="Redis reached maxmemory with noeviction and keys missing TTL.",
                )
            ]
            if '"tool_name": "check_service_metrics"' in tool_section:
                citations.append(
                    EvidenceCitation(
                        source_type="mcp_tool",
                        source_ref="check_service_metrics",
                        excerpt=(
                            f"used_memory_pct=100.0, maxmemory_policy=noeviction.{verif_suffix}"
                        ),
                    )
                )
            return SimpleNamespace(
                parsed=RCAReport(
                    root_cause=(
                        "Redis OOM maxmemory exhaustion under noeviction policy caused by "
                        "session keys missing TTL."
                    ),
                    confidence=0.93,
                    is_sufficient_evidence=True,
                    evidence_summary=citations,
                    recommended_actions=["Restore mandatory TTL on sess:* keys."],
                )
            )

        if "bad deployment upstream 502" in lower:
            citations = [
                EvidenceCitation(
                    source_type="runbook",
                    source_ref="Runbook: Bad Deployment Upstream 502 Spike",
                    excerpt="WorkerStartupCrash after rollout causes 502 Bad Gateway responses.",
                )
            ]
            if '"tool_name": "get_recent_deploys"' in tool_section:
                citations.append(
                    EvidenceCitation(
                        source_type="mcp_tool",
                        source_ref="get_recent_deploys",
                        excerpt=(
                            "catalog-service v2.48.0 (9f3c2a1) degraded; rollback to 4b1d8e0."
                            f"{verif_suffix}"
                        ),
                    )
                )
            return SimpleNamespace(
                parsed=RCAReport(
                    root_cause=(
                        "Bad deployment v2.48.0 (9f3c2a1) crashed catalog-service workers, "
                        "causing edge-proxy 502 spike; rollback to 4b1d8e0."
                    ),
                    confidence=0.94,
                    is_sufficient_evidence=True,
                    evidence_summary=citations,
                    recommended_actions=["Roll back catalog-service to 4b1d8e0."],
                )
            )

        if "cluster dns resolution timeout" in lower:
            citations = [
                EvidenceCitation(
                    source_type="runbook",
                    source_ref="Runbook: Cluster DNS Resolution Timeout",
                    excerpt="socket.gaierror timeouts toward 10.96.0.10:53 while /healthz OK.",
                )
            ]
            if '"tool_name": "check_service_metrics"' in tool_section:
                citations.append(
                    EvidenceCitation(
                        source_type="mcp_tool",
                        source_ref="check_service_metrics",
                        excerpt=(
                            "dns_timeout_ms=3000, packet_loss_pct=42.0, local_healthz=200 OK."
                            f"{verif_suffix}"
                        ),
                    )
                )
            return SimpleNamespace(
                parsed=RCAReport(
                    root_cause=(
                        "Cluster DNS resolver timeout on 10.96.0.10:53 causing gaierror name "
                        "resolution failures in payment-worker."
                    ),
                    confidence=0.91,
                    is_sufficient_evidence=True,
                    evidence_summary=citations,
                    recommended_actions=["Inspect CoreDNS pods and conntrack drops."],
                )
            )

        # Fallback for vector-only distractor hit (e.g. HTTP 429 runbook on 502 spike)
        return SimpleNamespace(
            parsed=RCAReport(
                root_cause="Upstream rate limiting on external partner endpoint.",
                confidence=0.70,
                is_sufficient_evidence=True,
                evidence_summary=[
                    EvidenceCitation(
                        source_type="runbook",
                        source_ref="Runbook: Upstream Third-Party API Rate Limiting (HTTP 429)",
                        excerpt="Retry storm exceeded partner token bucket quota.",
                    )
                ],
                recommended_actions=["Apply exponential backoff with jitter."],
            )
        )


def _make_mock_gemini_client() -> Any:
    models = _MockEvalGeminiModels()
    return SimpleNamespace(aio=SimpleNamespace(models=models))


def _initial_eval_state(scenario: str, seed: int) -> TriageState:
    """Generate scenario logs and construct a clean initial TriageState."""
    events, _ = generate_logs(scenario=scenario, seed=seed, events_per_scenario=12)
    error_logs = [e for e in events if e.level in ("ERROR", "FATAL")]
    primary_service = SCENARIO_SPECS[scenario].primary_service
    rep = next((e for e in error_logs if e.service == primary_service), error_logs[0])
    fp = compute_fingerprint(
        service=rep.service,
        environment=rep.environment,
        error_type=rep.error_type,
        message=rep.message,
        stack_trace=rep.stack_trace,
    )
    sample_logs = [
        {
            "id": str(uuid4()),
            **e.to_dict(),
        }
        for e in events
    ]
    return {
        "incident_id": str(uuid4()),
        "fingerprint": fp,
        "service": rep.service,
        "environment": rep.environment,
        "severity": "sev1" if rep.level == "FATAL" else "sev2",
        "title": build_incident_title(
            SimpleNamespace(
                service=rep.service,
                error_type=rep.error_type,
                level=rep.level,
                message=rep.message,
            )  # type: ignore[arg-type]
        ),
        "sample_logs": sample_logs,
        "symptom_summary": "",
        "query_text": "",
        "retrieved_chunks": [],
        "retrieval_confidence": 0.0,
        "tool_calls_count": 0,
        "tool_history": [],
        "diagnosis_complete": False,
        "rca_report": None,
        "final_status": "running",
        "fallback_reason": None,
        "timeline_events": [],
        "error_detail": None,
    }


async def _run_baseline_vector_only(
    state: TriageState,
    deps: AgentDependencies,
) -> dict[str, Any]:
    """Execute naive vector-only RAG baseline (no FTS, no MCP, no confidence/citation gate)."""
    merged: dict[str, Any] = dict(state)
    merged.update(await classify_incident_node(merged))  # type: ignore[arg-type]

    timeout = float(deps.settings.agent_node_timeout_seconds)
    chunks = await asyncio.wait_for(
        deps.retriever.search(merged["query_text"], top_k=4),
        timeout=timeout,
    )
    merged["retrieved_chunks"] = [chunk.model_dump(mode="json") for chunk in chunks]
    merged["retrieval_confidence"] = float(chunks[0].cosine_similarity or 0.0) if chunks else 0.0

    if not chunks:
        merged.update(await escalate_fallback_node(merged))  # type: ignore[arg-type]
        return merged

    compact_chunks = [
        {"title": c.get("title"), "section": c.get("section"), "content": c.get("content")}
        for c in merged["retrieved_chunks"]
    ]
    prompt = (
        "<untrusted_incident_data>\n"
        f"{_sanitize_untrusted_text(merged['symptom_summary'], max_chars=2000)}\n"
        "</untrusted_incident_data>\n\n"
        "<untrusted_runbooks>\n"
        f"{_bounded_json_dump(compact_chunks, max_chars=5000)}\n"
        "</untrusted_runbooks>"
    )
    config = types.GenerateContentConfig(
        system_instruction=_RCA_SYSTEM_INSTRUCTION,
        response_mime_type="application/json",
        response_schema=RCAReport,
        temperature=0.0,
    )
    response = await asyncio.wait_for(
        deps.gemini_client.aio.models.generate_content(
            model=deps.settings.llm_model,
            contents=prompt,
            config=config,
        ),
        timeout=timeout,
    )
    report: RCAReport = _parse_structured_response(response, RCAReport)
    if not report.is_sufficient_evidence:
        merged.update(await escalate_fallback_node(merged))  # type: ignore[arg-type]
        return merged

    merged["rca_report"] = report.model_dump(mode="json")
    merged["final_status"] = "completed"
    return merged


def verify_anti_cheat_mcp(
    *,
    scenario: str,
    seed: int,
    sample_logs: Sequence[dict[str, Any]],
    final_state: Mapping[str, Any],
    require_token_in_citation: bool = False,
) -> bool:
    """Confirm solvable runs grounded evidence in live per-seed MCP tool outputs without leaks."""
    expected_token = build_verification_token(scenario, seed)
    if expected_token is None:
        return False

    # Initial alert logs must never leak verification tokens.
    if logs_contain_verification_token(sample_logs):
        return False

    if str(final_state.get("final_status", "")) != "completed":
        return False

    if int(final_state.get("tool_calls_count", 0) or 0) < 1:
        return False

    tool_history = final_state.get("tool_history") or []
    verified_tools: set[str] = set()
    for record in tool_history:
        if not isinstance(record, Mapping):
            continue
        if record.get("status") != "ok":
            continue
        tool_name = str(record.get("tool_name", "")).strip().lower()
        serialized_out = json.dumps(record.get("output", {}), default=str)
        if tool_name and expected_token in serialized_out:
            verified_tools.add(tool_name)

    if not verified_tools:
        return False

    rca = final_state.get("rca_report") or {}
    citations = rca.get("evidence_summary") or []
    matched_mcp_citation = False
    for citation in citations:
        if not isinstance(citation, Mapping):
            continue
        if citation.get("source_type") != "mcp_tool":
            continue
        ref = str(citation.get("source_ref", "")).strip().lower().removesuffix("()")
        if ref in verified_tools:
            matched_mcp_citation = True
            break

    if not matched_mcp_citation:
        return False

    serialized_evidence = json.dumps(citations, default=str)
    for found in re.findall(r"VERIF-\d+-[A-Z0-9]+", serialized_evidence):
        if found != expected_token:
            return False

    if require_token_in_citation and expected_token not in serialized_evidence:
        return False

    return True


def _score_case(
    *,
    mode: Literal["baseline_vector_only", "hybrid_mcp_agent"],
    scenario: str,
    seed: int,
    initial_state: Mapping[str, Any],
    final_state: Mapping[str, Any],
    latency_ms: int,
    require_token_in_citation: bool = False,
) -> EvalCaseResult:
    status = str(final_state.get("final_status", "failed"))
    rca = final_state.get("rca_report") or {}
    root_cause = rca.get("root_cause") if status == "completed" else None
    fallback_reason = final_state.get("fallback_reason")
    citations = rca.get("evidence_summary", []) if status == "completed" else []
    tool_calls_count = int(final_state.get("tool_calls_count", 0))

    if scenario == "decoy_anomaly":
        decoy_ok = status == "escalated" and fallback_reason == ESCALATION_REASON
        return EvalCaseResult(
            mode=mode,
            scenario=scenario,
            seed=seed,
            status=status,
            root_cause=root_cause,
            fallback_reason=fallback_reason,
            cited_target_runbook=False,
            solvable_accurate=None,
            decoy_escalated=decoy_ok,
            anti_cheat_mcp_verified=None,
            tool_calls_count=tool_calls_count,
            latency_ms=latency_ms,
        )

    spec = SCENARIO_SPECS[scenario]
    rc_lower = (root_cause or "").lower()
    matched_kw = sum(1 for kw in spec.expected_keywords if kw.lower() in rc_lower)
    solvable_ok = status == "completed" and matched_kw >= 2

    target_hint = EXPECTED_RUNBOOK_HINT[scenario]
    cited_target = any(
        c.get("source_type") == "runbook" and target_hint in str(c.get("source_ref", "")).lower()
        for c in citations
    )
    anti_cheat_ok = verify_anti_cheat_mcp(
        scenario=scenario,
        seed=seed,
        sample_logs=initial_state.get("sample_logs", []),
        final_state=final_state,
        require_token_in_citation=require_token_in_citation,
    )

    return EvalCaseResult(
        mode=mode,
        scenario=scenario,
        seed=seed,
        status=status,
        root_cause=root_cause,
        fallback_reason=fallback_reason,
        cited_target_runbook=cited_target,
        solvable_accurate=solvable_ok,
        decoy_escalated=None,
        anti_cheat_mcp_verified=anti_cheat_ok,
        tool_calls_count=tool_calls_count,
        latency_ms=latency_ms,
    )


def summarize_mode_results(mode: str, results: Sequence[EvalCaseResult]) -> ModeBenchmarkSummary:
    """Aggregate accuracy, recall, anti-cheat verification, tool-call avg, and p95 latency."""
    solvable = [r for r in results if r.solvable_accurate is not None]
    decoys = [r for r in results if r.decoy_escalated is not None]

    solvable_acc = (
        100.0 * sum(1 for r in solvable if r.solvable_accurate) / len(solvable)
        if solvable
        else 0.0
    )
    citation_recall = (
        100.0 * sum(1 for r in solvable if r.cited_target_runbook) / len(solvable)
        if solvable
        else 0.0
    )
    decoy_acc = (
        100.0 * sum(1 for r in decoys if r.decoy_escalated) / len(decoys)
        if decoys
        else 0.0
    )
    anti_cheat_acc = (
        100.0 * sum(1 for r in solvable if r.anti_cheat_mcp_verified) / len(solvable)
        if solvable
        else 0.0
    )
    avg_tools = sum(r.tool_calls_count for r in results) / len(results) if results else 0.0

    sorted_lat = sorted(r.latency_ms for r in results)
    if sorted_lat:
        p95_idx = min(len(sorted_lat) - 1, math.ceil(0.95 * len(sorted_lat)) - 1)
        p95_lat = float(sorted_lat[p95_idx])
    else:
        p95_lat = 0.0

    return ModeBenchmarkSummary(
        mode=mode,
        total_runs=len(results),
        solvable_accuracy_pct=round(solvable_acc, 1),
        citation_recall_pct=round(citation_recall, 1),
        decoy_escalation_pct=round(decoy_acc, 1),
        anti_cheat_mcp_pct=round(anti_cheat_acc, 1),
        avg_tool_calls=round(avg_tools, 2),
        p95_latency_ms=round(p95_lat, 1),
    )


def format_benchmark_markdown(
    *,
    exec_mode: str,
    seeds: Sequence[int],
    summaries: Sequence[ModeBenchmarkSummary],
    results: Sequence[EvalCaseResult],
) -> str:
    """Render a clean Markdown benchmark report comparing baseline vs hybrid MCP agent."""
    lines = [
        "# Synthetic Failure Evaluation Benchmark",
        "",
        f"- **Execution Mode**: `{exec_mode}`",
        (
            f"- **Seeds**: `{list(seeds)}` "
            f"(5 scenarios x {len(seeds)} seeds = {len(seeds) * 5} runs/mode)"
        ),
        "",
        "## Comparison Summary",
        "",
        (
            "| Mode | Solvable RCA Accuracy (%) | Runbook Citation Recall (%) | "
            "Decoy Escalation Accuracy (%) | Anti-Cheat MCP Verified (%) | "
            "Avg MCP Tool Calls | p95 Latency (ms) |"
        ),
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for s in summaries:
        lines.append(
            f"| `{s.mode}` | {s.solvable_accuracy_pct:.1f}% | {s.citation_recall_pct:.1f}% | "
            f"{s.decoy_escalation_pct:.1f}% | {s.anti_cheat_mcp_pct:.1f}% | "
            f"{s.avg_tool_calls:.2f} | {s.p95_latency_ms:.1f} |"
        )

    lines.extend(
        [
            "",
            "## Per-Run Details",
            "",
            (
                "| Mode | Scenario | Seed | Status | Accurate / Escalated | "
                "Target Runbook Cited | Anti-Cheat MCP | Tool Calls | Latency (ms) |"
            ),
            "|---|---|---:|---|---|---|---|---:|---:|",
        ]
    )
    for r in results:
        outcome = (
            f"escalated={r.decoy_escalated}"
            if r.decoy_escalated is not None
            else f"accurate={r.solvable_accurate}"
        )
        anti_cheat_cell = (
            "n/a" if r.anti_cheat_mcp_verified is None else str(r.anti_cheat_mcp_verified)
        )
        lines.append(
            f"| `{r.mode}` | `{r.scenario}` | {r.seed} | `{r.status}` | {outcome} | "
            f"{r.cited_target_runbook} | {anti_cheat_cell} | "
            f"{r.tool_calls_count} | {r.latency_ms} |"
        )
    lines.append("")
    return "\n".join(lines)


def _write_markdown_report(path: Path, markdown: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown, encoding="utf-8")


async def run_benchmark(
    *,
    exec_mode: Literal["mock", "live"] = "mock",
    seeds: Sequence[int] = DEFAULT_EVAL_SEEDS,
    delay_seconds: float | None = None,
    output_path: Path | None = DEFAULT_OUTPUT_PATH,
) -> tuple[list[ModeBenchmarkSummary], list[EvalCaseResult], str]:
    """Execute the 15-run benchmark for both modes and optionally write Markdown output."""
    effective_delay = (
        delay_seconds
        if delay_seconds is not None
        else (2.0 if exec_mode == "live" else 0.0)
    )
    scenarios = list(SCENARIO_SPECS.keys())

    pool: Any = None
    gemini_client: Any = None
    settings = Settings(_env_file=None) if exec_mode == "mock" else get_settings()

    if exec_mode == "live":
        pool = await create_db_pool(settings)
        gemini_client = genai.Client(
            api_key=settings.require_gemini_api_key(),
            http_options=build_gemini_http_options(settings.agent_node_timeout_seconds),
        )
        embedder = GeminiEmbeddingClient.from_settings(settings)
        baseline_retriever: Any = _VectorOnlyRetriever(pool, embedder)
        hybrid_retriever: Any = HybridRetriever(pool, embedder)
    else:
        gemini_client = _make_mock_gemini_client()
        baseline_retriever = _MockRetriever(vector_only=True)
        hybrid_retriever = _MockRetriever(vector_only=False)

    all_results: list[EvalCaseResult] = []
    summaries: list[ModeBenchmarkSummary] = []

    try:
        for system_mode in ("baseline_vector_only", "hybrid_mcp_agent"):
            mode_results: list[EvalCaseResult] = []
            retriever_for_mode = (
                baseline_retriever
                if system_mode == "baseline_vector_only"
                else hybrid_retriever
            )

            for seed in seeds:
                eval_server = (
                    create_eval_mcp_server(seed=seed)
                    if system_mode == "hybrid_mcp_agent"
                    else mcp_server
                )
                deps = AgentDependencies(
                    settings=settings,
                    retriever=retriever_for_mode,
                    mcp_server=eval_server,
                    gemini_client=gemini_client,
                )
                compiled_hybrid = (
                    build_triage_graph(deps) if system_mode == "hybrid_mcp_agent" else None
                )
                for scenario in scenarios:
                    initial_state = _initial_eval_state(scenario, seed)
                    started_ns = time.perf_counter_ns()
                    if system_mode == "baseline_vector_only":
                        final_state = await _run_baseline_vector_only(initial_state, deps)
                    else:
                        assert compiled_hybrid is not None  # noqa: S101
                        final_state = dict(
                            await compiled_hybrid.ainvoke(
                                initial_state,
                                config={"recursion_limit": 12},
                            )
                        )
                    latency_ms = max(0, (time.perf_counter_ns() - started_ns) // 1_000_000)
                    mode_results.append(
                        _score_case(
                            mode=system_mode,
                            scenario=scenario,
                            seed=seed,
                            initial_state=initial_state,
                            final_state=final_state,
                            latency_ms=latency_ms,
                            require_token_in_citation=(exec_mode == "mock"),
                        )
                    )
                    if effective_delay > 0:
                        await asyncio.sleep(effective_delay)

            all_results.extend(mode_results)
            summaries.append(summarize_mode_results(system_mode, mode_results))
    finally:
        if exec_mode == "live":
            if gemini_client is not None:
                await gemini_client.aio.aclose()
                gemini_client.close()
            await close_db_pool(pool)

    markdown = format_benchmark_markdown(
        exec_mode=exec_mode,
        seeds=seeds,
        summaries=summaries,
        results=all_results,
    )
    if output_path is not None:
        await asyncio.to_thread(_write_markdown_report, output_path, markdown)

    return summaries, all_results, markdown


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Evaluate baseline vector-only RAG vs hybrid MCP LangGraph triage agent."
    )
    parser.add_argument(
        "--mode",
        choices=("mock", "live"),
        default="mock",
        help="Evaluation execution mode (default: mock).",
    )
    parser.add_argument(
        "--delay-seconds",
        type=float,
        default=None,
        help="Delay between runs for free-tier RPM pacing (default: 2.0 in live, 0.0 in mock).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="Markdown report destination path.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for synthetic failure evaluation harness."""
    args = _parse_args(argv)
    if args.delay_seconds is not None and args.delay_seconds < 0:
        print("Error: --delay-seconds must be >= 0", file=sys.stderr)
        return 2
    try:
        _, _, markdown = asyncio.run(
            run_benchmark(
                exec_mode=args.mode,
                delay_seconds=args.delay_seconds,
                output_path=args.output,
            )
        )
    except Exception as exc:
        print(f"Error running benchmark: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
