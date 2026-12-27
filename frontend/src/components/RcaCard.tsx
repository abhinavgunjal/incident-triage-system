"use client";

import { StatusBadge } from "@/components/StatusBadge";
import { formatConfidencePct, formatLatencyMs } from "@/lib/format";
import type { EvidenceCitation, RcaPresentationState } from "@/types/triage";

interface RcaCardProps {
  rca: RcaPresentationState | null;
}

const CITATION_LABELS: Record<EvidenceCitation["source_type"], string> = {
  runbook: "Runbook",
  mcp_tool: "MCP Tool",
  log_event: "Log Event",
};

const CITATION_STYLES: Record<EvidenceCitation["source_type"], string> = {
  runbook: "border-indigo-500/40 bg-indigo-500/15 text-indigo-300",
  mcp_tool: "border-cyan-500/40 bg-cyan-500/15 text-cyan-300",
  log_event: "border-slate-600/80 bg-slate-800/80 text-slate-300",
};

export function RcaCard({ rca }: RcaCardProps) {
  if (!rca) {
    return (
      <section className="flex flex-col rounded-xl border border-slate-800/90 bg-slate-900/70 p-4 shadow-lg shadow-black/30">
        <div className="mb-3 border-b border-slate-800 pb-3">
          <h2 className="text-sm font-semibold text-slate-100">
            RCA &amp; Escalation Report
          </h2>
          <p className="text-xs text-slate-400">
            Grounded citations and deterministic safety fallback
          </p>
        </div>
        <div className="flex min-h-[240px] flex-1 items-center justify-center rounded-lg border border-dashed border-slate-800 bg-slate-950/40 p-6 text-center">
          <p className="max-w-sm text-xs leading-relaxed text-slate-400">
            Once runbook retrieval, bounded MCP verification, and RCA synthesis
            finish, grounded citations or escalation details appear here.
          </p>
        </div>
      </section>
    );
  }

  const displayConfidence = rca.rcaConfidence ?? rca.retrievalConfidence;
  const isEscalated = rca.status === "escalated";
  const isTimedOut = rca.status === "timed_out";

  return (
    <section className="flex flex-col rounded-xl border border-slate-800/90 bg-slate-900/70 p-4 shadow-lg shadow-black/30">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">
            RCA &amp; Escalation Report
          </h2>
          <p className="font-mono text-[11px] text-slate-400">
            {rca.triageRunId ? `Run ${rca.triageRunId}` : "Run pending persistence"}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={rca.status} />
          <span className="rounded-md border border-slate-700/80 bg-slate-950/70 px-2 py-0.5 font-mono text-[11px] text-slate-200">
            Confidence: {formatConfidencePct(displayConfidence)}
          </span>
        </div>
      </div>

      {isEscalated ? (
        <div className="mb-4 rounded-lg border border-amber-500/50 bg-amber-500/10 p-4">
          <div className="flex items-center justify-between gap-2">
            <span className="font-mono text-xs font-semibold uppercase tracking-wide text-amber-300">
              Deterministic Safety Fallback
            </span>
            <span className="font-mono text-[11px] text-amber-200/90">
              Retrieval {formatConfidencePct(rca.retrievalConfidence)}
            </span>
          </div>
          <p className="mt-1.5 text-base font-semibold text-amber-100">
            {rca.fallbackReason ?? "Insufficient Evidence - Escalate"}
          </p>
          <p className="mt-1 text-xs leading-relaxed text-amber-200/80">
            Hybrid retrieval confidence fell below the safety threshold or MCP
            evidence remained ungrounded. Root cause generation was halted to
            prevent hallucinated remediation steps.
          </p>
        </div>
      ) : null}

      {isTimedOut ? (
        <div className="mb-4 rounded-lg border border-rose-500/40 bg-rose-500/10 p-4">
          <p className="font-mono text-xs font-semibold uppercase tracking-wide text-rose-300">
            Bounded Execution Timeout
          </p>
          <p className="mt-1 text-xs text-rose-100/90">
            A LangGraph node exceeded its per-node deadline cleanly without
            leaving an active lock. Re-run triage to retry with fresh quota.
          </p>
        </div>
      ) : null}

      {rca.rootCause ? (
        <div className="mb-4 rounded-lg border border-emerald-500/30 bg-emerald-950/20 p-3.5">
          <h3 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-emerald-300">
            Verified Root Cause
          </h3>
          <p className="mt-1.5 text-sm leading-relaxed text-slate-100">
            {rca.rootCause}
          </p>
        </div>
      ) : !isEscalated && !isTimedOut ? (
        <div className="mb-4 rounded-lg border border-slate-800 bg-slate-950/50 p-3.5 text-xs text-slate-400">
          Analyzing retrieved runbooks and MCP telemetry...
        </div>
      ) : null}

      {rca.evidenceSummary.length > 0 ? (
        <div className="mb-4">
          <h3 className="mb-2 font-mono text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Cited Evidence ({rca.evidenceSummary.length})
          </h3>
          <ul className="space-y-2">
            {rca.evidenceSummary.map((citation, idx) => (
              <li
                key={`${citation.source_type}-${citation.source_ref}-${idx}`}
                className="rounded-lg border border-slate-800 bg-slate-950/75 p-2.5"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    className={`rounded border px-1.5 py-0.5 font-mono text-[10px] font-medium uppercase ${
                      CITATION_STYLES[citation.source_type]
                    }`}
                  >
                    {CITATION_LABELS[citation.source_type]}
                  </span>
                  <span className="font-mono text-xs font-medium text-slate-200">
                    {citation.source_ref}
                  </span>
                </div>
                <p className="mt-1.5 font-mono text-[11px] leading-relaxed text-slate-400">
                  &ldquo;{citation.excerpt}&rdquo;
                </p>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {rca.recommendedActions.length > 0 ? (
        <div className="mb-4">
          <h3 className="mb-2 font-mono text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Recommended Actions
          </h3>
          <ol className="space-y-1.5">
            {rca.recommendedActions.map((action, idx) => (
              <li
                key={`${idx}-${action.slice(0, 24)}`}
                className="flex items-start gap-2 rounded-md border border-slate-800/80 bg-slate-950/50 px-3 py-2 text-xs text-slate-200"
              >
                <span className="font-mono text-[11px] font-semibold text-emerald-400">
                  {idx + 1}.
                </span>
                <span>{action}</span>
              </li>
            ))}
          </ol>
        </div>
      ) : null}

      <div className="mt-auto flex flex-wrap items-center justify-between gap-2 border-t border-slate-800 pt-3 font-mono text-[11px] text-slate-400">
        <span>
          Retrieval confidence: {formatConfidencePct(rca.retrievalConfidence)}
        </span>
        <span>
          MCP calls: {Math.min(3, rca.toolCallsCount)} / 3 · Latency:{" "}
          {formatLatencyMs(rca.latencyMs)}
        </span>
      </div>
    </section>
  );
}
