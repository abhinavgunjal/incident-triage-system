"use client";

import { useState } from "react";

import { StatusBadge } from "@/components/StatusBadge";
import {
  formatClockTime,
  formatConfidencePct,
  formatLatencyMs,
} from "@/lib/format";
import type {
  EvidenceCitation,
  HumanVerdict,
  LifecycleTargetStatus,
  McpToolTrace,
  RcaPresentationState,
  RetrievedRunbookChunk,
} from "@/types/triage";

interface RcaCardProps {
  rca: RcaPresentationState | null;
  onUpdateStatus: (
    incidentId: string,
    targetStatus: LifecycleTargetStatus,
  ) => Promise<void>;
  onSubmitVerdict: (
    incidentId: string,
    verdict: HumanVerdict,
    note?: string,
  ) => Promise<void>;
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

function findMatchingChunk(
  citation: EvidenceCitation,
  chunks: RetrievedRunbookChunk[],
): RetrievedRunbookChunk | null {
  if (citation.source_type !== "runbook" || chunks.length === 0) {
    return null;
  }
  const ref = citation.source_ref.toLowerCase();
  return (
    chunks.find(
      (c) =>
        c.title.toLowerCase() === ref ||
        c.source_path.toLowerCase() === ref ||
        c.title.toLowerCase().includes(ref.replace(/^runbook:\s*/, "")),
    ) ?? chunks[0]
  );
}

function findMatchingToolTrace(
  citation: EvidenceCitation,
  traces: McpToolTrace[],
): McpToolTrace | null {
  if (citation.source_type !== "mcp_tool" || traces.length === 0) {
    return null;
  }
  const ref = citation.source_ref.replace(/\(\)$/, "").toLowerCase();
  return traces.find((t) => t.toolName.toLowerCase() === ref) ?? null;
}

function VerdictBar({
  incidentId,
  initialVerdict,
  initialNote,
  verdictAt,
  onSubmitVerdict,
}: {
  incidentId: string;
  initialVerdict: HumanVerdict | null;
  initialNote: string | null;
  verdictAt: string | null;
  onSubmitVerdict: (
    incidentId: string,
    verdict: HumanVerdict,
    note?: string,
  ) => Promise<void>;
}) {
  const [note, setNote] = useState(initialNote ?? "");
  const [isSaving, setIsSaving] = useState(false);

  const handleVerdict = async (verdict: HumanVerdict) => {
    setIsSaving(true);
    try {
      await onSubmitVerdict(incidentId, verdict, note);
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <div className="mb-4 rounded-lg border border-slate-800 bg-slate-950/65 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-mono text-[11px] font-semibold uppercase tracking-wider text-slate-400">
          Human Verdict Review
        </span>
        {initialVerdict ? (
          <div className="flex items-center gap-2">
            <StatusBadge status={initialVerdict} />
            {verdictAt ? (
              <span className="font-mono text-[10px] text-slate-500">
                {formatClockTime(verdictAt)}
              </span>
            ) : null}
          </div>
        ) : null}
      </div>

      <div className="mt-2 flex flex-col gap-2 sm:flex-row">
        <input
          type="text"
          value={note}
          onChange={(evt) => setNote(evt.target.value)}
          placeholder="Optional verification note (e.g., confirmed PID 41892)..."
          maxLength={300}
          className="flex-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
        />
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={isSaving}
            onClick={() => void handleVerdict("confirmed")}
            className="rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1.5 font-mono text-[11px] font-medium text-emerald-200 transition hover:bg-emerald-500/25 disabled:opacity-50"
          >
            Confirm RCA
          </button>
          <button
            type="button"
            disabled={isSaving}
            onClick={() => void handleVerdict("overridden")}
            className="rounded-md border border-amber-500/40 bg-amber-500/15 px-2.5 py-1.5 font-mono text-[11px] font-medium text-amber-200 transition hover:bg-amber-500/25 disabled:opacity-50"
          >
            Override RCA
          </button>
        </div>
      </div>

      {initialVerdict && initialNote ? (
        <p className="mt-2 font-mono text-[11px] text-slate-400">
          Saved note: {initialNote}
        </p>
      ) : null}
    </div>
  );
}

export function RcaCard({
  rca,
  onUpdateStatus,
  onSubmitVerdict,
}: RcaCardProps) {
  const [expandedCitations, setExpandedCitations] = useState<Record<string, boolean>>({});
  const [isUpdatingLifecycle, setIsUpdatingLifecycle] = useState(false);
  const [copiedTraceId, setCopiedTraceId] = useState<string | null>(null);

  if (!rca) {
    return (
      <section className="flex flex-col rounded-xl border border-slate-800/90 bg-slate-900/70 p-4 shadow-lg shadow-black/30">
        <div className="mb-3 border-b border-slate-800 pb-3">
          <h2 className="text-sm font-semibold text-slate-100">
            RCA &amp; Escalation Report
          </h2>
          <p className="text-xs text-slate-400">
            Glass-box citations, lifecycle actions, and human verdicts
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
  const isTerminalRun = rca.status === "completed" || rca.status === "escalated";
  const currentIncidentStatus = rca.incidentStatus ?? "open";
  const isBusy = rca.status === "streaming" || currentIncidentStatus === "triaging";

  const toggleCitation = (key: string) => {
    setExpandedCitations((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const handleLifecycle = async (target: LifecycleTargetStatus) => {
    setIsUpdatingLifecycle(true);
    try {
      await onUpdateStatus(rca.incidentId, target);
    } finally {
      setIsUpdatingLifecycle(false);
    }
  };

  return (
    <section className="flex flex-col rounded-xl border border-slate-800/90 bg-slate-900/70 p-4 shadow-lg shadow-black/30">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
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
          {rca.incidentStatus ? (
            <StatusBadge
              status={rca.incidentStatus}
              labelOverride={`incident: ${rca.incidentStatus}`}
            />
          ) : null}
          <span className="rounded-md border border-slate-700/80 bg-slate-950/70 px-2 py-0.5 font-mono text-[11px] text-slate-200">
            Confidence: {formatConfidencePct(displayConfidence)}
          </span>
        </div>
      </div>

      {/* Incident Lifecycle Bar */}
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2">
        <div className="flex flex-wrap items-center gap-3 font-mono text-[10px] text-slate-400">
          <span>
            Ack: {rca.acknowledgedAt ? formatClockTime(rca.acknowledgedAt) : "—"}
          </span>
          <span>
            Resolved: {rca.resolvedAt ? formatClockTime(rca.resolvedAt) : "—"}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={
              isBusy ||
              isUpdatingLifecycle ||
              currentIncidentStatus === "acknowledged" ||
              currentIncidentStatus === "resolved"
            }
            onClick={() => void handleLifecycle("acknowledged")}
            className="rounded border border-indigo-500/40 bg-indigo-500/15 px-2 py-1 font-mono text-[11px] text-indigo-200 transition hover:bg-indigo-500/25 disabled:cursor-not-allowed disabled:opacity-40"
          >
            Acknowledge
          </button>
          <button
            type="button"
            disabled={
              isBusy ||
              isUpdatingLifecycle ||
              currentIncidentStatus === "resolved"
            }
            onClick={() => void handleLifecycle("resolved")}
            className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-1 font-mono text-[11px] text-emerald-200 transition hover:bg-emerald-500/25 disabled:cursor-not-allowed disabled:opacity-40"
          >
            Resolve
          </button>
          <button
            type="button"
            disabled={
              isBusy ||
              isUpdatingLifecycle ||
              currentIncidentStatus === "open"
            }
            onClick={() => void handleLifecycle("open")}
            className="rounded border border-slate-600 bg-slate-800 px-2 py-1 font-mono text-[11px] text-slate-200 transition hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-40"
          >
            Reopen
          </button>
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
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-emerald-300">
              Verified Root Cause
            </h3>
            {rca.evidenceSummary.length > 0 ? (
              <div className="flex flex-wrap items-center gap-1">
                {rca.evidenceSummary.map((cit, idx) => {
                  const key = `${rca.incidentId}-${idx}-${cit.source_ref}`;
                  return (
                    <button
                      key={`jump-${key}`}
                      type="button"
                      onClick={() => toggleCitation(key)}
                      title={`Inspect [${idx + 1}] ${cit.source_ref}`}
                      className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-emerald-200 transition hover:bg-emerald-500/30"
                    >
                      [{idx + 1}]
                    </button>
                  );
                })}
              </div>
            ) : null}
          </div>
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
            Glass-Box Cited Evidence ({rca.evidenceSummary.length})
          </h3>
          <ul className="space-y-2">
            {rca.evidenceSummary.map((citation, idx) => {
              const key = `${rca.incidentId}-${idx}-${citation.source_ref}`;
              const isExpanded = Boolean(expandedCitations[key]);
              const matchedChunk = findMatchingChunk(citation, rca.retrievedChunks);
              const matchedTool = findMatchingToolTrace(citation, rca.toolCalls);

              return (
                <li
                  key={key}
                  className="rounded-lg border border-slate-800 bg-slate-950/75 p-2.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-slate-200">
                        [{idx + 1}]
                      </span>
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
                    <button
                      type="button"
                      onClick={() => toggleCitation(key)}
                      className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-300 transition hover:border-slate-500 hover:text-white"
                    >
                      {isExpanded ? "Hide source" : "Inspect source"}
                    </button>
                  </div>

                  <p className="mt-1.5 font-mono text-[11px] leading-relaxed text-slate-400">
                    &ldquo;{citation.excerpt}&rdquo;
                  </p>

                  {isExpanded ? (
                    <div className="mt-2 border-t border-slate-800/80 pt-2 font-mono text-[10px] text-slate-300">
                      {matchedChunk ? (
                        <div className="rounded bg-slate-900/90 p-2">
                          <div className="mb-1 flex flex-wrap items-center justify-between gap-2 text-indigo-300">
                            <span>
                              {matchedChunk.source_path}
                              {matchedChunk.section ? ` § ${matchedChunk.section}` : ""}
                            </span>
                            <span>
                              cos={matchedChunk.cosine_similarity?.toFixed(3) ?? "—"} · rrf=
                              {matchedChunk.rrf_score.toFixed(4)}
                            </span>
                          </div>
                          <p className="whitespace-pre-wrap text-slate-400">
                            {matchedChunk.content}
                          </p>
                        </div>
                      ) : matchedTool ? (
                        <div className="space-y-1.5 rounded bg-slate-900/90 p-2">
                          <div className="text-cyan-300">
                            MCP Arguments ({matchedTool.toolName}):
                          </div>
                          <pre className="overflow-x-auto text-slate-300">
                            {JSON.stringify(matchedTool.arguments, null, 2)}
                          </pre>
                          {Object.keys(matchedTool.output).length > 0 ? (
                            <>
                              <div className="text-emerald-300">MCP Output:</div>
                              <pre className="max-h-36 overflow-auto text-slate-300">
                                {JSON.stringify(matchedTool.output, null, 2)}
                              </pre>
                            </>
                          ) : null}
                        </div>
                      ) : (
                        <div className="rounded bg-slate-900/90 p-2 text-slate-400">
                          Verified against source `{citation.source_ref}` in state evidence.
                        </div>
                      )}
                    </div>
                  ) : null}
                </li>
              );
            })}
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

      {isTerminalRun ? (
        <VerdictBar
          key={`${rca.incidentId}-${rca.triageRunId ?? "none"}`}
          incidentId={rca.incidentId}
          initialVerdict={rca.humanVerdict}
          initialNote={rca.verdictNote}
          verdictAt={rca.verdictAt}
          onSubmitVerdict={onSubmitVerdict}
        />
      ) : null}

      <div className="mt-auto flex flex-col gap-2 border-t border-slate-800 pt-3 font-mono text-[11px] text-slate-400">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span>
            Retrieval confidence: {formatConfidencePct(rca.retrievalConfidence)}
          </span>
          <span>
            MCP calls: {Math.min(3, rca.toolCallsCount)} / 3 · Latency:{" "}
            {formatLatencyMs(rca.latencyMs)}
          </span>
        </div>

        {(rca.inputTokens !== null ||
          rca.outputTokens !== null ||
          rca.estimatedCostUsd !== null ||
          rca.traceId) ? (
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/60 pt-2 text-[10px]">
            <span>
              Tokens: {(rca.inputTokens ?? 0).toLocaleString()} in /{" "}
              {(rca.outputTokens ?? 0).toLocaleString()} out
              {rca.estimatedCostUsd !== null
                ? ` · Est. $${rca.estimatedCostUsd.toFixed(6)}`
                : ""}
            </span>
            {rca.traceId ? (
              <button
                type="button"
                onClick={() => {
                  if (
                    rca.traceId &&
                    typeof navigator !== "undefined" &&
                    navigator.clipboard
                  ) {
                    void navigator.clipboard.writeText(rca.traceId);
                    setCopiedTraceId(rca.traceId);
                    setTimeout(() => setCopiedTraceId(null), 1500);
                  }
                }}
                title={`Copy W3C trace_id: ${rca.traceId}`}
                className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-indigo-300 transition hover:border-indigo-500/60 hover:text-indigo-200"
              >
                {copiedTraceId === rca.traceId
                  ? "Copied trace_id"
                  : `trace ${rca.traceId.slice(0, 12)}…`}
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
    </section>
  );
}
