"use client";

import { formatLatencyMs } from "@/lib/format";
import type { MetricsOverviewResponse } from "@/types/triage";

interface MetricsBarProps {
  metrics: MetricsOverviewResponse | null;
  isLoading: boolean;
}

export function MetricsBar({ metrics, isLoading }: MetricsBarProps) {
  const accuracyValue =
    metrics && metrics.confirmed_accuracy_pct !== null
      ? `${metrics.confirmed_accuracy_pct.toFixed(1)}%`
      : "No verdicts yet";

  const accuracySub = metrics
    ? metrics.verdicts_total > 0
      ? `${metrics.verdicts_confirmed} / ${metrics.verdicts_total} confirmed`
      : "Submit Confirm / Override on an RCA"
    : isLoading
      ? "Loading verdict metrics..."
      : "Metrics unavailable";

  const latencyValue = metrics
    ? `${formatLatencyMs(metrics.median_latency_ms)} / ${formatLatencyMs(
        metrics.p95_latency_ms,
      )}`
    : "—";

  const latencySub = metrics
    ? `${metrics.completed_runs} completed · ${metrics.escalated_runs} escalated`
    : "p50 / p95 wall time";

  const mcpValue = metrics ? `${metrics.avg_mcp_tool_calls.toFixed(2)} / 3` : "—";
  const mcpSub = metrics
    ? `${metrics.total_runs} runs · ${metrics.total_incidents} incidents`
    : "Bounded tool calls";

  const totalTokens = metrics
    ? metrics.total_input_tokens + metrics.total_output_tokens
    : 0;
  const tokensValue = metrics ? `${totalTokens.toLocaleString()} tok` : "—";
  const tokensSub = metrics
    ? `$${metrics.estimated_avg_cost_usd.toFixed(5)} avg/run ($${metrics.estimated_total_cost_usd.toFixed(4)} total)`
    : "Estimated LLM spend";

  return (
    <section
      aria-label="Observability and Closed-Loop Accuracy"
      className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4"
    >
      <div className="rounded-xl border border-slate-800/90 bg-slate-900/70 px-3.5 py-2.5 shadow-sm shadow-black/20">
        <p className="font-mono text-[10px] font-semibold uppercase tracking-wider text-slate-400">
          Closed-Loop Accuracy
        </p>
        <p className="mt-1 text-base font-semibold text-emerald-300">
          {accuracyValue}
        </p>
        <p className="mt-0.5 truncate font-mono text-[11px] text-slate-400">
          {accuracySub}
        </p>
      </div>

      <div className="rounded-xl border border-slate-800/90 bg-slate-900/70 px-3.5 py-2.5 shadow-sm shadow-black/20">
        <p className="font-mono text-[10px] font-semibold uppercase tracking-wider text-slate-400">
          Latency (p50 / p95)
        </p>
        <p className="mt-1 font-mono text-base font-semibold text-slate-100">
          {latencyValue}
        </p>
        <p className="mt-0.5 truncate font-mono text-[11px] text-slate-400">
          {latencySub}
        </p>
      </div>

      <div className="rounded-xl border border-slate-800/90 bg-slate-900/70 px-3.5 py-2.5 shadow-sm shadow-black/20">
        <p className="font-mono text-[10px] font-semibold uppercase tracking-wider text-slate-400">
          Avg MCP Calls / Run
        </p>
        <p className="mt-1 font-mono text-base font-semibold text-cyan-300">
          {mcpValue}
        </p>
        <p className="mt-0.5 truncate font-mono text-[11px] text-slate-400">
          {mcpSub}
        </p>
      </div>

      <div className="rounded-xl border border-slate-800/90 bg-slate-900/70 px-3.5 py-2.5 shadow-sm shadow-black/20">
        <p className="font-mono text-[10px] font-semibold uppercase tracking-wider text-slate-400">
          Token Usage &amp; Est. Cost
        </p>
        <p className="mt-1 font-mono text-base font-semibold text-indigo-300">
          {tokensValue}
        </p>
        <p className="mt-0.5 truncate font-mono text-[11px] text-slate-400">
          {tokensSub}
        </p>
      </div>
    </section>
  );
}
