"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { fetchEventSource } from "@microsoft/fetch-event-source";

import { buildStreamUrl, fetchIncidentDetail } from "@/lib/api";
import type {
  EvidenceCitation,
  HumanVerdict,
  IncidentDetailResponse,
  IncidentStatus,
  LiveTimelineItem,
  McpToolTrace,
  PersistedTimelineEvent,
  RcaPresentationState,
  RetrievedRunbookChunk,
  StreamEventName,
  TriageRunStatus,
} from "@/types/triage";

interface StreamHandlersOptions {
  onComplete?: () => void;
}

class FatalStreamError extends Error {
  readonly statusCode: number;

  constructor(message: string, statusCode: number) {
    super(message);
    this.name = "FatalStreamError";
    this.statusCode = statusCode;
  }
}

class TransientStreamError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "TransientStreamError";
  }
}

function mapPersistedEvent(
  event: PersistedTimelineEvent,
  index: number,
): LiveTimelineItem {
  const metadata = event.metadata ?? {};
  let eventName: StreamEventName = "classified";
  if (event.step === "retrieve_runbooks") {
    eventName = event.status === "timed_out" ? "timed_out" : "runbooks_retrieved";
  } else if (event.step === "diagnose_with_mcp") {
    eventName =
      event.status === "timed_out"
        ? "timed_out"
        : typeof metadata.tool_name === "string"
          ? "mcp_tool_called"
          : "classified";
  } else if (event.step === "generate_rca") {
    eventName =
      event.status === "timed_out"
        ? "timed_out"
        : event.status === "completed"
          ? "rca_generated"
          : "escalated";
  } else if (event.step === "escalate_fallback") {
    eventName = "escalated";
  } else if (event.status === "failed") {
    eventName = "failed";
  }

  return {
    id: `persisted-${index}-${event.step}-${event.timestamp}`,
    eventName,
    step: event.step,
    status: event.status,
    timestamp: event.timestamp,
    detail: event.detail,
    toolName: typeof metadata.tool_name === "string" ? metadata.tool_name : undefined,
    callIndex: typeof metadata.call_index === "number" ? metadata.call_index : undefined,
    latencyMs: typeof metadata.latency_ms === "number" ? metadata.latency_ms : undefined,
    retrievalConfidence:
      typeof metadata.retrieval_confidence === "number"
        ? metadata.retrieval_confidence
        : undefined,
    toolArguments:
      metadata.arguments && typeof metadata.arguments === "object"
        ? (metadata.arguments as Record<string, unknown>)
        : undefined,
    metadata,
  };
}

function buildStateFromDetail(detail: IncidentDetailResponse): {
  timeline: LiveTimelineItem[];
  rca: RcaPresentationState;
} {
  const run = detail.latest_triage_run;
  const rawEvents =
    run?.timeline_events && run.timeline_events.length > 0
      ? run.timeline_events
      : detail.timeline_events;
  const timeline = rawEvents.map(mapPersistedEvent);

  const toolCalls: McpToolTrace[] = timeline
    .filter((item) => item.eventName === "mcp_tool_called" && item.toolName)
    .map((item) => ({
      callIndex: item.callIndex ?? null,
      toolName: item.toolName ?? "unknown",
      arguments: item.toolArguments ?? {},
      output: item.toolOutput ?? {},
      status: item.status,
      latencyMs: item.latencyMs ?? null,
    }));

  const fallbackStatus: TriageRunStatus =
    detail.status === "escalated" ? "escalated" : "queued";

  const rca: RcaPresentationState = {
    incidentId: detail.id,
    triageRunId: run?.triage_run_id ?? null,
    status: run?.status ?? fallbackStatus,
    incidentStatus: detail.status,
    acknowledgedAt: detail.acknowledged_at,
    resolvedAt: detail.resolved_at,
    replayed: true,
    toolCallsCount: run?.tool_calls_count ?? 0,
    retrievalConfidence: run?.retrieval_confidence ?? null,
    rcaConfidence: run?.retrieval_confidence ?? null,
    rootCause: run?.root_cause ?? null,
    fallbackReason:
      run?.fallback_reason ??
      (detail.status === "escalated" ? "Insufficient Evidence - Escalate" : null),
    evidenceSummary: run?.evidence_summary ?? [],
    recommendedActions: run?.recommended_actions ?? [],
    retrievedChunks: [],
    toolCalls,
    humanVerdict: run?.human_verdict ?? null,
    verdictNote: run?.verdict_note ?? null,
    verdictAt: run?.verdict_at ?? null,
    inputTokens: run?.input_tokens ?? null,
    outputTokens: run?.output_tokens ?? null,
    estimatedCostUsd: run?.estimated_cost_usd ?? null,
    traceId: run?.trace_id ?? null,
    latencyMs: run?.latency_ms ?? null,
  };

  return { timeline, rca };
}

function safeParseJson(raw: string): Record<string, unknown> {
  if (!raw || raw.trim().length === 0) {
    return {};
  }
  try {
    const parsed: unknown = JSON.parse(raw);
    return parsed && typeof parsed === "object"
      ? (parsed as Record<string, unknown>)
      : {};
  } catch {
    return {};
  }
}

function createInitialRca(incidentId: string, replayed: boolean): RcaPresentationState {
  return {
    incidentId,
    triageRunId: null,
    status: "streaming",
    incidentStatus: null,
    acknowledgedAt: null,
    resolvedAt: null,
    replayed,
    toolCallsCount: 0,
    retrievalConfidence: null,
    rcaConfidence: null,
    rootCause: null,
    fallbackReason: null,
    evidenceSummary: [],
    recommendedActions: [],
    retrievedChunks: [],
    toolCalls: [],
    humanVerdict: null,
    verdictNote: null,
    verdictAt: null,
    inputTokens: null,
    outputTokens: null,
    estimatedCostUsd: null,
    traceId: null,
    latencyMs: null,
  };
}

export function useTriageStream({ onComplete }: StreamHandlersOptions = {}) {
  const abortControllerRef = useRef<AbortController | null>(null);
  const seqRef = useRef(0);
  const activeIncidentRef = useRef<string | null>(null);
  const lastEventIdRef = useRef<string | null>(null);
  const retryCountRef = useRef(0);
  const manualStopRef = useRef(false);
  const receivedDoneRef = useRef(false);
  const onCompleteRef = useRef(onComplete);

  useEffect(() => {
    onCompleteRef.current = onComplete;
  }, [onComplete]);

  const [selectedIncidentId, setSelectedIncidentId] = useState<string | null>(null);
  const [timeline, setTimeline] = useState<LiveTimelineItem[]>([]);
  const [rca, setRca] = useState<RcaPresentationState | null>(null);
  const [isStreaming, setIsStreaming] = useState(false);
  const [canResume, setCanResume] = useState(false);
  const [streamError, setStreamError] = useState<string | null>(null);

  const abortActiveRequest = useCallback(() => {
    if (abortControllerRef.current !== null) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
  }, []);

  const stopStream = useCallback(() => {
    manualStopRef.current = true;
    abortActiveRequest();
    setIsStreaming(false);
    if (!receivedDoneRef.current && activeIncidentRef.current !== null) {
      setCanResume(true);
    }
  }, [abortActiveRequest]);

  useEffect(() => {
    return () => {
      abortActiveRequest();
    };
  }, [abortActiveRequest]);

  const hydrateDetailMetadata = useCallback(async (incidentId: string) => {
    try {
      const detail = await fetchIncidentDetail(incidentId);
      if (activeIncidentRef.current !== incidentId) {
        return;
      }
      const run = detail.latest_triage_run;
      setRca((prev) =>
        prev && prev.incidentId === incidentId
          ? {
              ...prev,
              incidentStatus: detail.status,
              acknowledgedAt: detail.acknowledged_at,
              resolvedAt: detail.resolved_at,
              humanVerdict: run?.human_verdict ?? prev.humanVerdict,
              verdictNote: run?.verdict_note ?? prev.verdictNote,
              verdictAt: run?.verdict_at ?? prev.verdictAt,
              inputTokens: run?.input_tokens ?? prev.inputTokens,
              outputTokens: run?.output_tokens ?? prev.outputTokens,
              estimatedCostUsd: run?.estimated_cost_usd ?? prev.estimatedCostUsd,
              traceId: run?.trace_id ?? prev.traceId,
            }
          : prev,
      );
    } catch {
      // Metadata hydration is best-effort after stream completion.
    }
  }, []);

  const loadFromDetailFallback = useCallback(
    async (incidentId: string, originalErrorMessage: string) => {
      try {
        const detail = await fetchIncidentDetail(incidentId);
        if (activeIncidentRef.current !== incidentId) {
          return;
        }
        const hydrated = buildStateFromDetail(detail);
        receivedDoneRef.current = true;
        setCanResume(false);
        setTimeline(hydrated.timeline);
        setRca(hydrated.rca);
        setStreamError(null);
      } catch {
        if (activeIncidentRef.current === incidentId) {
          setStreamError(originalErrorMessage);
        }
      }
    },
    [],
  );

  const connectStream = useCallback(
    (
      incidentId: string,
      options?: { replayed?: boolean; resume?: boolean },
    ) => {
      const isResume = Boolean(options?.resume);
      abortActiveRequest();
      manualStopRef.current = false;
      retryCountRef.current = 0;

      if (!isResume) {
        activeIncidentRef.current = incidentId;
        lastEventIdRef.current = null;
        receivedDoneRef.current = false;
        seqRef.current = 0;
        setSelectedIncidentId(incidentId);
        setTimeline([]);
        setRca(createInitialRca(incidentId, Boolean(options?.replayed)));
      } else {
        setRca((prev) =>
          prev ? { ...prev, status: "streaming" } : createInitialRca(incidentId, false),
        );
      }

      setStreamError(null);
      setCanResume(false);
      setIsStreaming(true);

      const controller = new AbortController();
      abortControllerRef.current = controller;

      const appendTimelineItem = (
        eventName: StreamEventName,
        streamId: string | undefined,
        data: Record<string, unknown>,
      ) => {
        if (activeIncidentRef.current !== incidentId) {
          return;
        }
        seqRef.current += 1;
        const itemId = streamId
          ? `${incidentId}-${eventName}-${streamId}`
          : `${incidentId}-${eventName}-${seqRef.current}`;
        const timestamp =
          typeof data.timestamp === "string"
            ? data.timestamp
            : new Date().toISOString();

        let detailText = typeof data.detail === "string" ? data.detail : "";
        if (!detailText && eventName === "rca_generated") {
          detailText = "Generated grounded Root Cause Analysis";
        } else if (!detailText && eventName === "escalated") {
          detailText =
            typeof data.fallback_reason === "string"
              ? data.fallback_reason
              : "Insufficient Evidence - Escalate";
        } else if (!detailText && eventName === "done") {
          detailText =
            data.replayed === true
              ? `Replayed completed run (${String(data.status ?? "done")})`
              : `Workflow finished (${String(data.status ?? "done")})`;
        }

        const chunks = Array.isArray(data.chunks)
          ? (data.chunks as RetrievedRunbookChunk[])
          : undefined;
        const toolArgs =
          data.arguments && typeof data.arguments === "object"
            ? (data.arguments as Record<string, unknown>)
            : undefined;
        const toolOut =
          data.output && typeof data.output === "object"
            ? (data.output as Record<string, unknown>)
            : undefined;

        const item: LiveTimelineItem = {
          id: itemId,
          streamId,
          eventName,
          step: typeof data.step === "string" ? data.step : eventName,
          status: typeof data.status === "string" ? data.status : "completed",
          timestamp,
          detail: detailText,
          toolName: typeof data.tool_name === "string" ? data.tool_name : undefined,
          callIndex: typeof data.call_index === "number" ? data.call_index : undefined,
          latencyMs: typeof data.latency_ms === "number" ? data.latency_ms : undefined,
          retrievalConfidence:
            typeof data.retrieval_confidence === "number"
              ? data.retrieval_confidence
              : undefined,
          chunks,
          toolArguments: toolArgs,
          toolOutput: toolOut,
          metadata:
            data.metadata && typeof data.metadata === "object"
              ? (data.metadata as Record<string, unknown>)
              : undefined,
        };

        setTimeline((prev) => {
          if (streamId && prev.some((existing) => existing.streamId === streamId)) {
            return prev;
          }
          return [...prev, item];
        });
      };

      const requestHeaders: Record<string, string> = {
        Accept: "text/event-stream",
      };
      if (isResume && lastEventIdRef.current) {
        requestHeaders["Last-Event-ID"] = lastEventIdRef.current;
      }

      void fetchEventSource(buildStreamUrl(incidentId), {
        method: "GET",
        headers: requestHeaders,
        signal: controller.signal,
        openWhenHidden: true,

        async onopen(response) {
          const contentType = response.headers.get("content-type") ?? "";
          if (response.ok && contentType.includes("text/event-stream")) {
            retryCountRef.current = 0;
            return;
          }
          if (response.status >= 400 && response.status < 500) {
            let detail = `Stream request failed (HTTP ${response.status})`;
            try {
              const errJson = (await response.json()) as { detail?: unknown };
              if (typeof errJson.detail === "string" && errJson.detail.trim()) {
                detail = errJson.detail;
              }
            } catch {
              // Ignore non-JSON bodies
            }
            if (response.status === 429) {
              const retryAfter = response.headers.get("retry-after");
              detail = retryAfter
                ? `${detail} (retry after ${retryAfter}s)`
                : detail;
            }
            throw new FatalStreamError(detail, response.status);
          }
          throw new TransientStreamError(
            `Unexpected SSE stream status HTTP ${response.status}`,
          );
        },

        onmessage(msg) {
          if (activeIncidentRef.current !== incidentId) {
            return;
          }
          if (msg.id) {
            lastEventIdRef.current = msg.id;
          }
          if (!msg.event) {
            return;
          }
          const eventName = msg.event as StreamEventName;
          const data = safeParseJson(msg.data);
          appendTimelineItem(eventName, msg.id || undefined, data);

          if (eventName === "runbooks_retrieved") {
            const conf =
              typeof data.retrieval_confidence === "number"
                ? data.retrieval_confidence
                : null;
            const chunks = Array.isArray(data.chunks)
              ? (data.chunks as RetrievedRunbookChunk[])
              : [];
            setRca((prev) =>
              prev
                ? {
                    ...prev,
                    retrievalConfidence: conf ?? prev.retrievalConfidence,
                    retrievedChunks:
                      chunks.length > 0 ? chunks : prev.retrievedChunks,
                  }
                : prev,
            );
          } else if (eventName === "mcp_tool_called") {
            const callIndex =
              typeof data.call_index === "number" ? data.call_index : null;
            const toolName =
              typeof data.tool_name === "string" ? data.tool_name : "unknown";
            const trace: McpToolTrace = {
              callIndex,
              toolName,
              arguments:
                data.arguments && typeof data.arguments === "object"
                  ? (data.arguments as Record<string, unknown>)
                  : {},
              output:
                data.output && typeof data.output === "object"
                  ? (data.output as Record<string, unknown>)
                  : {},
              status: typeof data.status === "string" ? data.status : "ok",
              latencyMs:
                typeof data.latency_ms === "number" ? data.latency_ms : null,
            };
            setRca((prev) =>
              prev
                ? {
                    ...prev,
                    toolCallsCount:
                      callIndex !== null
                        ? Math.max(prev.toolCallsCount, callIndex)
                        : prev.toolCallsCount,
                    toolCalls: [...prev.toolCalls, trace],
                  }
                : prev,
            );
          } else if (eventName === "rca_generated") {
            setRca((prev) =>
              prev
                ? {
                    ...prev,
                    status: "completed",
                    rootCause:
                      typeof data.root_cause === "string"
                        ? data.root_cause
                        : prev.rootCause,
                    rcaConfidence:
                      typeof data.confidence === "number"
                        ? data.confidence
                        : prev.rcaConfidence,
                    evidenceSummary: Array.isArray(data.evidence_summary)
                      ? (data.evidence_summary as EvidenceCitation[])
                      : prev.evidenceSummary,
                    recommendedActions: Array.isArray(data.recommended_actions)
                      ? data.recommended_actions.map(String)
                      : prev.recommendedActions,
                  }
                : prev,
            );
          } else if (eventName === "escalated") {
            setRca((prev) =>
              prev
                ? {
                    ...prev,
                    status: "escalated",
                    fallbackReason:
                      typeof data.fallback_reason === "string"
                        ? data.fallback_reason
                        : "Insufficient Evidence - Escalate",
                    retrievalConfidence:
                      typeof data.retrieval_confidence === "number"
                        ? data.retrieval_confidence
                        : prev.retrievalConfidence,
                  }
                : prev,
            );
          } else if (eventName === "timed_out") {
            setRca((prev) => (prev ? { ...prev, status: "timed_out" } : prev));
          } else if (eventName === "failed") {
            setRca((prev) => (prev ? { ...prev, status: "failed" } : prev));
          } else if (eventName === "done") {
            receivedDoneRef.current = true;
            setCanResume(false);
            setRca((prev) => {
              const finalStatus =
                typeof data.status === "string"
                  ? (data.status as TriageRunStatus)
                  : prev?.status ?? "completed";
              return {
                incidentId,
                triageRunId:
                  typeof data.triage_run_id === "string"
                    ? data.triage_run_id
                    : prev?.triageRunId ?? null,
                status: finalStatus,
                incidentStatus:
                  finalStatus === "escalated" ? "escalated" : prev?.incidentStatus ?? "open",
                acknowledgedAt: prev?.acknowledgedAt ?? null,
                resolvedAt: prev?.resolvedAt ?? null,
                replayed: Boolean(data.replayed),
                toolCallsCount:
                  typeof data.tool_calls_count === "number"
                    ? data.tool_calls_count
                    : prev?.toolCallsCount ?? 0,
                retrievalConfidence:
                  typeof data.retrieval_confidence === "number"
                    ? data.retrieval_confidence
                    : prev?.retrievalConfidence ?? null,
                rcaConfidence: prev?.rcaConfidence ?? null,
                rootCause:
                  typeof data.root_cause === "string"
                    ? data.root_cause
                    : prev?.rootCause ?? null,
                fallbackReason:
                  typeof data.fallback_reason === "string"
                    ? data.fallback_reason
                    : prev?.fallbackReason ?? null,
                evidenceSummary: Array.isArray(data.evidence_summary)
                  ? (data.evidence_summary as EvidenceCitation[])
                  : prev?.evidenceSummary ?? [],
                recommendedActions: Array.isArray(data.recommended_actions)
                  ? data.recommended_actions.map(String)
                  : prev?.recommendedActions ?? [],
                retrievedChunks: prev?.retrievedChunks ?? [],
                toolCalls: prev?.toolCalls ?? [],
                humanVerdict: prev?.humanVerdict ?? null,
                verdictNote: prev?.verdictNote ?? null,
                verdictAt: prev?.verdictAt ?? null,
                inputTokens:
                  typeof data.input_tokens === "number"
                    ? data.input_tokens
                    : prev?.inputTokens ?? null,
                outputTokens:
                  typeof data.output_tokens === "number"
                    ? data.output_tokens
                    : prev?.outputTokens ?? null,
                estimatedCostUsd:
                  typeof data.estimated_cost_usd === "number"
                    ? data.estimated_cost_usd
                    : prev?.estimatedCostUsd ?? null,
                traceId:
                  typeof data.trace_id === "string"
                    ? data.trace_id
                    : prev?.traceId ?? null,
                latencyMs:
                  typeof data.latency_ms === "number"
                    ? data.latency_ms
                    : prev?.latencyMs ?? null,
              };
            });
            controller.abort();
            if (abortControllerRef.current === controller) {
              abortControllerRef.current = null;
            }
            setIsStreaming(false);
            void hydrateDetailMetadata(incidentId);
            onCompleteRef.current?.();
          }
        },

        onerror(err) {
          if (manualStopRef.current || controller.signal.aborted) {
            throw err;
          }
          if (err instanceof FatalStreamError) {
            if (err.statusCode === 409) {
              void loadFromDetailFallback(incidentId, err.message);
            } else if (activeIncidentRef.current === incidentId) {
              setStreamError(err.message);
            }
            setIsStreaming(false);
            throw err;
          }

          retryCountRef.current += 1;
          if (retryCountRef.current > 3) {
            if (activeIncidentRef.current === incidentId) {
              setStreamError("SSE stream disconnected after 3 retry attempts.");
              setCanResume(true);
            }
            setIsStreaming(false);
            throw err;
          }

          const baseDelay = Math.min(8000, 1000 * 2 ** (retryCountRef.current - 1));
          const jitter = Math.floor(Math.random() * 400);
          return baseDelay + jitter;
        },
      })
        .then(() => {
          if (
            activeIncidentRef.current === incidentId &&
            !receivedDoneRef.current &&
            !manualStopRef.current
          ) {
            setIsStreaming(false);
            setCanResume(true);
          }
        })
        .catch(() => {
          if (activeIncidentRef.current === incidentId) {
            setIsStreaming(false);
          }
        });
    },
    [abortActiveRequest, hydrateDetailMetadata, loadFromDetailFallback],
  );

  const openIncidentStream = useCallback(
    (incidentId: string, initialMeta?: { replayed?: boolean }) => {
      connectStream(incidentId, { replayed: initialMeta?.replayed, resume: false });
    },
    [connectStream],
  );

  const resumeStream = useCallback(() => {
    if (!activeIncidentRef.current || receivedDoneRef.current) {
      return;
    }
    connectStream(activeIncidentRef.current, { resume: true });
  }, [connectStream]);

  const applyLifecycleUpdate = useCallback(
    (update: {
      incidentId: string;
      status: IncidentStatus;
      acknowledgedAt: string | null;
      resolvedAt: string | null;
    }) => {
      setRca((prev) =>
        prev && prev.incidentId === update.incidentId
          ? {
              ...prev,
              incidentStatus: update.status,
              acknowledgedAt: update.acknowledgedAt,
              resolvedAt: update.resolvedAt,
            }
          : prev,
      );
    },
    [],
  );

  const applyVerdictUpdate = useCallback(
    (update: {
      incidentId: string;
      verdict: HumanVerdict;
      note: string | null;
      verdictAt: string;
    }) => {
      setRca((prev) =>
        prev && prev.incidentId === update.incidentId
          ? {
              ...prev,
              humanVerdict: update.verdict,
              verdictNote: update.note,
              verdictAt: update.verdictAt,
            }
          : prev,
      );
    },
    [],
  );

  return {
    selectedIncidentId,
    timeline,
    rca,
    isStreaming,
    canResume,
    streamError,
    openIncidentStream,
    stopStream,
    resumeStream,
    applyLifecycleUpdate,
    applyVerdictUpdate,
  };
}
