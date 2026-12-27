"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { buildStreamUrl, fetchIncidentDetail } from "@/lib/api";
import type {
  EvidenceCitation,
  IncidentDetailResponse,
  LiveTimelineItem,
  PersistedTimelineEvent,
  RcaPresentationState,
  StreamEventName,
  TriageRunStatus,
} from "@/types/triage";

interface StreamHandlersOptions {
  onComplete?: () => void;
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

  const fallbackStatus: TriageRunStatus =
    detail.status === "escalated" ? "escalated" : "queued";
  const rca: RcaPresentationState = {
    incidentId: detail.id,
    triageRunId: run?.triage_run_id ?? null,
    status: run?.status ?? fallbackStatus,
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
    latencyMs: run?.latency_ms ?? null,
  };

  return { timeline, rca };
}

function safeParseJson(raw: string): Record<string, unknown> {
  try {
    const parsed: unknown = JSON.parse(raw);
    return parsed && typeof parsed === "object"
      ? (parsed as Record<string, unknown>)
      : {};
  } catch {
    return {};
  }
}

export function useTriageStream({ onComplete }: StreamHandlersOptions = {}) {
  const eventSourceRef = useRef<EventSource | null>(null);
  const seqRef = useRef(0);
  const activeIncidentRef = useRef<string | null>(null);
  const onCompleteRef = useRef(onComplete);

  useEffect(() => {
    onCompleteRef.current = onComplete;
  }, [onComplete]);

  const [selectedIncidentId, setSelectedIncidentId] = useState<string | null>(null);
  const [timeline, setTimeline] = useState<LiveTimelineItem[]>([]);
  const [rca, setRca] = useState<RcaPresentationState | null>(null);
  const [isStreaming, setIsStreaming] = useState(false);
  const [streamError, setStreamError] = useState<string | null>(null);

  const closeStream = useCallback(() => {
    if (eventSourceRef.current !== null) {
      eventSourceRef.current.close();
      eventSourceRef.current = null;
    }
    setIsStreaming(false);
  }, []);

  useEffect(() => {
    return () => {
      closeStream();
    };
  }, [closeStream]);

  const loadFromDetailFallback = useCallback(
    async (incidentId: string, originalErrorMessage: string) => {
      try {
        const detail = await fetchIncidentDetail(incidentId);
        if (activeIncidentRef.current !== incidentId) {
          return;
        }
        const hydrated = buildStateFromDetail(detail);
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

  const openIncidentStream = useCallback(
    (incidentId: string, initialMeta?: { replayed?: boolean }) => {
      closeStream();
      activeIncidentRef.current = incidentId;
      seqRef.current = 0;

      setSelectedIncidentId(incidentId);
      setStreamError(null);
      setTimeline([]);
      setIsStreaming(true);
      setRca({
        incidentId,
        triageRunId: null,
        status: "streaming",
        replayed: Boolean(initialMeta?.replayed),
        toolCallsCount: 0,
        retrievalConfidence: null,
        rcaConfidence: null,
        rootCause: null,
        fallbackReason: null,
        evidenceSummary: [],
        recommendedActions: [],
        latencyMs: null,
      });

      const source = new EventSource(buildStreamUrl(incidentId));
      eventSourceRef.current = source;

      const appendItem = (eventName: StreamEventName, data: Record<string, unknown>) => {
        if (activeIncidentRef.current !== incidentId) {
          return;
        }
        seqRef.current += 1;
        const itemId = `${incidentId}-${eventName}-${seqRef.current}`;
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

        const item: LiveTimelineItem = {
          id: itemId,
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
          metadata:
            data.metadata && typeof data.metadata === "object"
              ? (data.metadata as Record<string, unknown>)
              : undefined,
        };

        setTimeline((prev) => [...prev, item]);
      };

      source.addEventListener("classified", (evt) => {
        const data = safeParseJson((evt as MessageEvent<string>).data);
        appendItem("classified", data);
      });

      source.addEventListener("runbooks_retrieved", (evt) => {
        const data = safeParseJson((evt as MessageEvent<string>).data);
        appendItem("runbooks_retrieved", data);
        if (typeof data.retrieval_confidence === "number") {
          const conf = data.retrieval_confidence;
          setRca((prev) =>
            prev ? { ...prev, retrievalConfidence: conf } : prev,
          );
        }
      });

      source.addEventListener("mcp_tool_called", (evt) => {
        const data = safeParseJson((evt as MessageEvent<string>).data);
        appendItem("mcp_tool_called", data);
        const callIndex = typeof data.call_index === "number" ? data.call_index : null;
        if (callIndex !== null) {
          setRca((prev) =>
            prev
              ? { ...prev, toolCallsCount: Math.max(prev.toolCallsCount, callIndex) }
              : prev,
          );
        }
      });

      source.addEventListener("rca_generated", (evt) => {
        const data = safeParseJson((evt as MessageEvent<string>).data);
        appendItem("rca_generated", data);
        setRca((prev) =>
          prev
            ? {
                ...prev,
                status: "completed",
                rootCause:
                  typeof data.root_cause === "string" ? data.root_cause : prev.rootCause,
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
      });

      source.addEventListener("escalated", (evt) => {
        const data = safeParseJson((evt as MessageEvent<string>).data);
        appendItem("escalated", data);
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
      });

      source.addEventListener("timed_out", (evt) => {
        const data = safeParseJson((evt as MessageEvent<string>).data);
        appendItem("timed_out", data);
        setRca((prev) => (prev ? { ...prev, status: "timed_out" } : prev));
      });

      source.addEventListener("failed", (evt) => {
        const data = safeParseJson((evt as MessageEvent<string>).data);
        appendItem("failed", data);
        setRca((prev) => (prev ? { ...prev, status: "failed" } : prev));
      });

      source.addEventListener("done", (evt) => {
        const data = safeParseJson((evt as MessageEvent<string>).data);
        appendItem("done", data);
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
            latencyMs:
              typeof data.latency_ms === "number"
                ? data.latency_ms
                : prev?.latencyMs ?? null,
          };
        });
        source.close();
        if (eventSourceRef.current === source) {
          eventSourceRef.current = null;
        }
        setIsStreaming(false);
        onCompleteRef.current?.();
      });

      source.onerror = () => {
        source.close();
        if (eventSourceRef.current === source) {
          eventSourceRef.current = null;
        }
        setIsStreaming(false);
        void loadFromDetailFallback(
          incidentId,
          "SSE stream disconnected or incident could not be claimed.",
        );
      };
    },
    [closeStream, loadFromDetailFallback],
  );

  return {
    selectedIncidentId,
    timeline,
    rca,
    isStreaming,
    streamError,
    openIncidentStream,
    closeStream,
  };
}
