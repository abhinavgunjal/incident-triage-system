"use client";

import { useState } from "react";

import { StatusBadge } from "@/components/StatusBadge";
import { formatClockTime, formatConfidencePct, formatLatencyMs } from "@/lib/format";
import type { LiveTimelineItem } from "@/types/triage";

interface TriageTimelineProps {
  items: LiveTimelineItem[];
  toolCallsCount: number;
  isStreaming: boolean;
  canResume: boolean;
  replayed: boolean;
  selectedIncidentId: string | null;
  onStop: () => void;
  onResume: () => void;
}

const EVENT_ACCENT: Record<string, string> = {
  classified: "border-l-sky-400",
  runbooks_retrieved: "border-l-indigo-400",
  mcp_tool_called: "border-l-cyan-400",
  rca_generated: "border-l-emerald-400",
  escalated: "border-l-amber-400",
  timed_out: "border-l-rose-400",
  failed: "border-l-rose-500",
  done: "border-l-slate-500",
};

export function TriageTimeline({
  items,
  toolCallsCount,
  isStreaming,
  canResume,
  replayed,
  selectedIncidentId,
  onStop,
  onResume,
}: TriageTimelineProps) {
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});
  const clampedTools = Math.min(3, Math.max(0, toolCallsCount));

  const toggleItem = (id: string) => {
    setExpandedIds((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  return (
    <section className="flex flex-col rounded-xl border border-slate-800/90 bg-slate-900/70 p-4 shadow-lg shadow-black/30">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">
            Live SSE Triage Timeline
          </h2>
          <p className="font-mono text-[11px] text-slate-400">
            {selectedIncidentId
              ? `Incident ${selectedIncidentId}`
              : "Trigger a scenario or pick an incident to inspect"}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div
            className="flex items-center gap-2 rounded-md border border-slate-700/80 bg-slate-950/70 px-2.5 py-1"
            title="Strict LangGraph conditional edge limit: maximum 3 MCP tool calls per triage run"
          >
            <span className="font-mono text-[11px] font-medium text-cyan-300">
              {clampedTools} / 3 MCP calls
            </span>
            <div className="flex items-center gap-1">
              {[1, 2, 3].map((slot) => (
                <span
                  key={slot}
                  className={`h-1.5 w-3 rounded-full ${
                    slot <= clampedTools ? "bg-cyan-400" : "bg-slate-700"
                  }`}
                />
              ))}
            </div>
          </div>

          {isStreaming ? (
            <>
              <span className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/40 bg-sky-500/15 px-2.5 py-1 font-mono text-[11px] text-sky-300">
                <span className="h-2 w-2 animate-pulse rounded-full bg-sky-400" />
                STREAMING LIVE
              </span>
              <button
                type="button"
                onClick={onStop}
                className="rounded-md border border-rose-500/40 bg-rose-500/15 px-2.5 py-1 font-mono text-[11px] font-medium text-rose-200 transition hover:bg-rose-500/25"
              >
                Stop
              </button>
            </>
          ) : canResume ? (
            <button
              type="button"
              onClick={onResume}
              className="rounded-md border border-sky-500/50 bg-sky-500/20 px-2.5 py-1 font-mono text-[11px] font-medium text-sky-200 transition hover:bg-sky-500/30"
            >
              Resume Stream
            </button>
          ) : items.length > 0 ? (
            <StatusBadge
              status={replayed ? "open" : "completed"}
              labelOverride={replayed ? "REPLAYED" : "STREAM CLOSED"}
            />
          ) : null}
        </div>
      </div>

      {items.length === 0 ? (
        <div className="flex min-h-[240px] flex-1 flex-col items-center justify-center rounded-lg border border-dashed border-slate-800 bg-slate-950/40 p-6 text-center">
          {isStreaming ? (
            <div className="flex flex-col items-center gap-2">
              <div className="h-5 w-5 animate-spin rounded-full border-2 border-sky-400 border-t-transparent" />
              <p className="text-sm text-slate-300">
                Waiting for first LangGraph SSE node update...
              </p>
            </div>
          ) : (
            <p className="max-w-sm text-xs leading-relaxed text-slate-400">
              Select one of the failure scenarios above to ingest a live burst
              and watch each LangGraph step stream over resumable Redis Streams SSE.
            </p>
          )}
        </div>
      ) : (
        <ol className="space-y-2.5">
          {items.map((item) => {
            const accent = EVENT_ACCENT[item.eventName] ?? "border-l-slate-600";
            const hasChunks = Boolean(item.chunks && item.chunks.length > 0);
            const hasToolPayload =
              item.eventName === "mcp_tool_called" &&
              (Boolean(item.toolArguments && Object.keys(item.toolArguments).length > 0) ||
                Boolean(item.toolOutput && Object.keys(item.toolOutput).length > 0));
            const isInspectable = hasChunks || hasToolPayload;
            const isExpanded = Boolean(expandedIds[item.id]);

            return (
              <li
                key={item.id}
                className={`rounded-lg border border-slate-800/90 border-l-2 bg-slate-950/75 px-3 py-2.5 ${accent}`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-xs font-semibold text-slate-100">
                      {item.eventName}
                    </span>
                    <StatusBadge status={item.status} />
                    {item.toolName ? (
                      <span className="rounded bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[11px] text-cyan-300">
                        tool: {item.toolName}
                        {item.callIndex ? ` (#${item.callIndex})` : ""}
                      </span>
                    ) : null}
                    {typeof item.retrievalConfidence === "number" ? (
                      <span className="rounded bg-indigo-500/15 px-1.5 py-0.5 font-mono text-[11px] text-indigo-300">
                        retrieval {formatConfidencePct(item.retrievalConfidence)}
                      </span>
                    ) : null}
                    {typeof item.latencyMs === "number" ? (
                      <span className="font-mono text-[11px] text-slate-400">
                        {formatLatencyMs(item.latencyMs)}
                      </span>
                    ) : null}
                  </div>
                  <div className="flex items-center gap-2">
                    {isInspectable ? (
                      <button
                        type="button"
                        onClick={() => toggleItem(item.id)}
                        className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-300 transition hover:border-slate-500 hover:text-white"
                      >
                        {isExpanded ? "Hide trace" : "Inspect"}
                      </button>
                    ) : null}
                    <time className="font-mono text-[11px] text-slate-500">
                      {formatClockTime(item.timestamp)}
                    </time>
                  </div>
                </div>

                {item.detail ? (
                  <p className="mt-1.5 text-xs leading-relaxed text-slate-300">
                    {item.detail}
                  </p>
                ) : null}

                {isExpanded && hasChunks && item.chunks ? (
                  <div className="mt-2.5 space-y-2 border-t border-slate-800/80 pt-2">
                    {item.chunks.map((chunk, idx) => (
                      <div
                        key={`${chunk.source_path}-${idx}`}
                        className="rounded border border-slate-800 bg-slate-900/70 p-2 text-[11px]"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-indigo-300">
                          <span>
                            {chunk.title}
                            {chunk.section ? ` § ${chunk.section}` : ""}
                          </span>
                          <span className="text-slate-400">
                            cos={chunk.cosine_similarity?.toFixed(3) ?? "—"} · fts_rank=
                            {chunk.fts_rank ?? "—"}
                          </span>
                        </div>
                        <p className="mt-1 line-clamp-3 font-mono text-[10px] leading-relaxed text-slate-400">
                          {chunk.content}
                        </p>
                      </div>
                    ))}
                  </div>
                ) : null}

                {isExpanded && hasToolPayload ? (
                  <div className="mt-2.5 grid gap-2 border-t border-slate-800/80 pt-2 font-mono text-[10px]">
                    {item.toolArguments ? (
                      <div>
                        <span className="text-cyan-300">Input arguments:</span>
                        <pre className="mt-1 overflow-x-auto rounded bg-slate-900/80 p-2 text-slate-300">
                          {JSON.stringify(item.toolArguments, null, 2)}
                        </pre>
                      </div>
                    ) : null}
                    {item.toolOutput && Object.keys(item.toolOutput).length > 0 ? (
                      <div>
                        <span className="text-emerald-300">Read-only output:</span>
                        <pre className="mt-1 max-h-40 overflow-auto rounded bg-slate-900/80 p-2 text-slate-300">
                          {JSON.stringify(item.toolOutput, null, 2)}
                        </pre>
                      </div>
                    ) : null}
                  </div>
                ) : null}
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
