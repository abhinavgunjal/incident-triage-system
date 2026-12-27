import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { EventSourceMessage } from "@microsoft/fetch-event-source";

import { useTriageStream } from "@/hooks/useTriageStream";

interface MockFetchEventSourceInit {
  headers?: Record<string, string>;
  signal?: AbortSignal;
  onopen?: (response: Response) => Promise<void>;
  onmessage?: (msg: EventSourceMessage) => void;
  onerror?: (err: unknown) => number | null | undefined | void;
}

interface CapturedFetchOptions extends MockFetchEventSourceInit {
  url: string;
}

const capturedCalls: CapturedFetchOptions[] = [];
let resolveStreamPromise: (() => void) | null = null;

vi.mock("@microsoft/fetch-event-source", () => ({
  fetchEventSource: vi.fn((url: string, options: MockFetchEventSourceInit) => {
    capturedCalls.push({ ...options, url });
    return new Promise<void>((resolve) => {
      resolveStreamPromise = resolve;
    });
  }),
}));

vi.mock("@/lib/api", () => ({
  buildStreamUrl: (incidentId: string) =>
    `http://localhost:8000/api/v1/incidents/${encodeURIComponent(incidentId)}/stream`,
  fetchIncidentDetail: vi.fn(async (incidentId: string) => ({
    id: incidentId,
    fingerprint: "fp-test",
    external_fingerprint: null,
    title: "checkout-api timeout",
    service: "checkout-api",
    environment: "production",
    severity: "sev1",
    status: "open",
    first_seen_at: "2026-12-27T10:00:00Z",
    last_seen_at: "2026-12-27T10:01:00Z",
    acknowledged_at: null,
    resolved_at: null,
    event_count: 5,
    created_at: "2026-12-27T10:00:00Z",
    updated_at: "2026-12-27T10:01:00Z",
    latest_triage_run: null,
    timeline_events: [],
  })),
}));

describe("useTriageStream", () => {
  beforeEach(() => {
    capturedCalls.length = 0;
    resolveStreamPromise = null;
    vi.clearAllMocks();
  });

  it("halts retries immediately on HTTP 429 and surfaces clear error banner", async () => {
    const { result } = renderHook(() => useTriageStream());

    act(() => {
      result.current.openIncidentStream("inc-rate-limit");
    });

    expect(capturedCalls).toHaveLength(1);
    const call = capturedCalls[0];

    const rateLimitedResponse = new Response(
      JSON.stringify({ detail: "Rate limit exceeded for simulation" }),
      {
        status: 429,
        headers: {
          "Content-Type": "application/json",
          "Retry-After": "42",
        },
      },
    );

    let caughtError: unknown = null;
    try {
      await act(async () => {
        await call.onopen?.(rateLimitedResponse);
      });
    } catch (err) {
      caughtError = err;
    }

    expect(caughtError).toBeInstanceOf(Error);

    let rethrownError: unknown = null;
    act(() => {
      try {
        call.onerror?.(caughtError);
      } catch (err) {
        rethrownError = err;
      }
    });
    expect(rethrownError).toBe(caughtError);

    expect(result.current.isStreaming).toBe(false);
    expect(result.current.streamError).toContain("Rate limit exceeded for simulation");
    expect(result.current.streamError).toContain("42s");
  });

  it("tracks SSE Last-Event-ID and sends it on resume without duplicating events", async () => {
    const { result } = renderHook(() => useTriageStream());

    act(() => {
      result.current.openIncidentStream("inc-resume-1");
    });

    const firstCall = capturedCalls[0];
    await act(async () => {
      await firstCall.onopen?.(
        new Response(null, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        }),
      );
    });

    act(() => {
      firstCall.onmessage?.({
        id: "1735000100-0",
        event: "classified",
        retry: undefined,
        data: JSON.stringify({
          step: "classify_incident",
          status: "completed",
          timestamp: "2026-12-27T10:00:01Z",
          detail: "Classified checkout-api PoolTimeoutError",
        }),
      });
      firstCall.onmessage?.({
        id: "1735000100-1",
        event: "runbooks_retrieved",
        retry: undefined,
        data: JSON.stringify({
          step: "retrieve_runbooks",
          status: "completed",
          timestamp: "2026-12-27T10:00:02Z",
          retrieval_confidence: 0.89,
          detail: "Retrieved 2 runbook chunk(s)",
        }),
      });
    });

    expect(result.current.timeline).toHaveLength(2);

    // Transient network error triggers bounded backoff delay rather than throwing.
    let retryDelay: unknown = undefined;
    act(() => {
      retryDelay = firstCall.onerror?.(new Error("transient network drop"));
    });
    expect(typeof retryDelay).toBe("number");
    expect(Number(retryDelay)).toBeGreaterThanOrEqual(1000);

    // Stop then manually resume using tracked Last-Event-ID.
    act(() => {
      result.current.stopStream();
    });
    expect(result.current.canResume).toBe(true);

    act(() => {
      result.current.resumeStream();
    });

    expect(capturedCalls).toHaveLength(2);
    const secondCall = capturedCalls[1];
    expect(secondCall.headers?.["Last-Event-ID"]).toBe("1735000100-1");

    await act(async () => {
      await secondCall.onopen?.(
        new Response(null, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        }),
      );
    });

    // Re-delivering id 1735000100-1 must deduplicate cleanly; done completes the timeline.
    await act(async () => {
      secondCall.onmessage?.({
        id: "1735000100-1",
        event: "runbooks_retrieved",
        retry: undefined,
        data: JSON.stringify({
          step: "retrieve_runbooks",
          status: "completed",
          timestamp: "2026-12-27T10:00:02Z",
          detail: "Retrieved 2 runbook chunk(s)",
        }),
      });
      secondCall.onmessage?.({
        id: "1735000100-2",
        event: "done",
        retry: undefined,
        data: JSON.stringify({
          triage_run_id: "run-xyz",
          incident_id: "inc-resume-1",
          status: "completed",
          tool_calls_count: 1,
          retrieval_confidence: 0.89,
          root_cause: "Pool exhausted due to lock contention.",
          input_tokens: 320,
          output_tokens: 90,
          estimated_cost_usd: 0.000051,
          trace_id: "4bf92f3577b34da6a3ce929d0e0e4736",
          replayed: false,
        }),
      });
    });

    expect(result.current.timeline).toHaveLength(3);
    expect(result.current.isStreaming).toBe(false);
    expect(result.current.canResume).toBe(false);
    expect(result.current.rca?.traceId).toBe("4bf92f3577b34da6a3ce929d0e0e4736");
    resolveStreamPromise?.();
  });

  it("aborts AbortController cleanly on stopStream and unmount", () => {
    const { result, unmount } = renderHook(() => useTriageStream());

    act(() => {
      result.current.openIncidentStream("inc-stop");
    });

    const firstSignal = capturedCalls[0].signal;
    expect(firstSignal?.aborted).toBe(false);

    act(() => {
      result.current.stopStream();
    });
    expect(firstSignal?.aborted).toBe(true);
    expect(result.current.isStreaming).toBe(false);

    act(() => {
      result.current.openIncidentStream("inc-unmount");
    });
    const secondSignal = capturedCalls[1].signal;
    expect(secondSignal?.aborted).toBe(false);

    unmount();
    expect(secondSignal?.aborted).toBe(true);
  });
});
