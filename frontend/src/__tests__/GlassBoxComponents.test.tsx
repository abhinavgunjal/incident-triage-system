import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { MetricsBar } from "@/components/MetricsBar";
import { RcaCard } from "@/components/RcaCard";
import type { MetricsOverviewResponse, RcaPresentationState } from "@/types/triage";

describe("Glass-Box RcaCard & MetricsBar", () => {
  it("renders numbered citations, expandable evidence, lifecycle/verdict controls, and trace_id chip", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    const onUpdateStatus = vi.fn().mockResolvedValue(undefined);
    const onSubmitVerdict = vi.fn().mockResolvedValue(undefined);

    const sampleRca: RcaPresentationState = {
      incidentId: "inc-glass-1",
      triageRunId: "run-glass-1",
      status: "completed",
      incidentStatus: "open",
      acknowledgedAt: null,
      resolvedAt: null,
      replayed: false,
      toolCallsCount: 1,
      retrievalConfidence: 0.91,
      rcaConfidence: 0.94,
      rootCause: "PostgreSQL connection pool saturation on checkout-api orders table.",
      fallbackReason: null,
      evidenceSummary: [
        {
          source_type: "runbook",
          source_ref: "Runbook: PostgreSQL Connection Pool Exhaustion",
          excerpt: "Lock:tuple waits exhaust fixed connection pool size.",
        },
        {
          source_type: "mcp_tool",
          source_ref: "check_service_metrics",
          excerpt: "pool_active=20, pool_waiting=47, blocking_pid=41892.",
        },
      ],
      recommendedActions: ["Terminate blocking query pid 41892 and set lock_timeout."],
      retrievedChunks: [
        {
          title: "Runbook: PostgreSQL Connection Pool Exhaustion",
          section: "Remediation",
          source_path: "backend/data/runbooks/01_db_pool_exhaustion.md",
          content: "Detailed lock contention diagnostics for checkout-api.",
          cosine_similarity: 0.912,
          fts_rank: 1,
          rrf_score: 0.032,
        },
      ],
      toolCalls: [
        {
          callIndex: 1,
          toolName: "check_service_metrics",
          arguments: { service: "checkout-api" },
          output: { db_pool: { pool_waiting: 47, blocking_pid: 41892 } },
          status: "ok",
          latencyMs: 12,
        },
      ],
      humanVerdict: null,
      verdictNote: null,
      verdictAt: null,
      inputTokens: 450,
      outputTokens: 145,
      estimatedCostUsd: 0.000185,
      traceId: "4bf92f3577b34da6a3ce929d0e0e4736",
      latencyMs: 1450,
    };

    render(
      <RcaCard
        rca={sampleRca}
        onUpdateStatus={onUpdateStatus}
        onSubmitVerdict={onSubmitVerdict}
      />,
    );

    expect(
      screen.getByText(/PostgreSQL connection pool saturation on checkout-api/i),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "[1]" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "[2]" })).toBeInTheDocument();
    expect(screen.getByText(/450 in \/ 145 out/i)).toBeInTheDocument();
    expect(screen.getByText(/Est\. \$0\.000185/i)).toBeInTheDocument();

    // Expand runbook citation [1] and inspect underlying chunk provenance
    fireEvent.click(screen.getByRole("button", { name: "[1]" }));
    expect(
      screen.getByText(/Detailed lock contention diagnostics for checkout-api/i),
    ).toBeInTheDocument();

    // Copy W3C trace_id chip
    const traceChip = screen.getByTitle(/4bf92f3577b34da6a3ce929d0e0e4736/i);
    fireEvent.click(traceChip);
    expect(writeText).toHaveBeenCalledWith("4bf92f3577b34da6a3ce929d0e0e4736");

    // Trigger lifecycle actions
    fireEvent.click(screen.getByRole("button", { name: "Acknowledge" }));
    await waitFor(() => {
      expect(onUpdateStatus).toHaveBeenCalledWith("inc-glass-1", "acknowledged");
    });

    fireEvent.click(screen.getByRole("button", { name: "Resolve" }));
    await waitFor(() => {
      expect(onUpdateStatus).toHaveBeenCalledWith("inc-glass-1", "resolved");
    });

    // Submit human review verdicts (Confirm + Override)
    const noteInput = screen.getByPlaceholderText(/Optional verification note/i);
    fireEvent.change(noteInput, { target: { value: "Verified Lock:tuple" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm RCA" }));
    await waitFor(() => {
      expect(onSubmitVerdict).toHaveBeenCalledWith(
        "inc-glass-1",
        "confirmed",
        "Verified Lock:tuple",
      );
    });

    fireEvent.click(screen.getByRole("button", { name: "Override RCA" }));
    await waitFor(() => {
      expect(onSubmitVerdict).toHaveBeenCalledWith(
        "inc-glass-1",
        "overridden",
        "Verified Lock:tuple",
      );
    });
  });

  it("renders MetricsBar empty verdict state and populated closed-loop telemetry", () => {
    const emptyMetrics: MetricsOverviewResponse = {
      total_incidents: 3,
      total_runs: 2,
      completed_runs: 2,
      escalated_runs: 0,
      timed_out_runs: 0,
      median_latency_ms: null,
      p95_latency_ms: null,
      avg_mcp_tool_calls: 1.5,
      verdicts_total: 0,
      verdicts_confirmed: 0,
      verdicts_overridden: 0,
      confirmed_accuracy_pct: null,
      total_input_tokens: 0,
      total_output_tokens: 0,
      avg_tokens_per_run: 0,
      estimated_total_cost_usd: 0,
      estimated_avg_cost_usd: 0,
      by_service: [],
    };

    const { rerender } = render(
      <MetricsBar metrics={emptyMetrics} isLoading={false} />,
    );
    expect(screen.getByText("No verdicts yet")).toBeInTheDocument();

    const populated: MetricsOverviewResponse = {
      ...emptyMetrics,
      total_incidents: 12,
      total_runs: 10,
      completed_runs: 8,
      escalated_runs: 2,
      median_latency_ms: 4200,
      p95_latency_ms: 11200,
      avg_mcp_tool_calls: 1.8,
      verdicts_total: 8,
      verdicts_confirmed: 7,
      verdicts_overridden: 1,
      confirmed_accuracy_pct: 87.5,
      total_input_tokens: 10000,
      total_output_tokens: 2000,
      avg_tokens_per_run: 1200,
      estimated_total_cost_usd: 0.0021,
      estimated_avg_cost_usd: 0.00021,
    };

    rerender(<MetricsBar metrics={populated} isLoading={false} />);
    expect(screen.getByText("87.5%")).toBeInTheDocument();
    expect(screen.getByText("7 / 8 confirmed")).toBeInTheDocument();
    expect(screen.getByText("1.80 / 3")).toBeInTheDocument();
    expect(screen.getByText("12,000 tok")).toBeInTheDocument();
  });
});
