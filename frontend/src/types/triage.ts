export type ScenarioId =
  | "db_pool_exhaustion"
  | "redis_oom"
  | "bad_deploy_502"
  | "dns_timeout"
  | "decoy_anomaly";

export interface ScenarioDefinition {
  id: ScenarioId;
  label: string;
  service: string;
  summary: string;
  isDecoy?: boolean;
}

export type IncidentSeverity = "sev1" | "sev2" | "sev3" | "sev4";
export type IncidentStatus =
  | "open"
  | "triaging"
  | "acknowledged"
  | "resolved"
  | "escalated";

export type LifecycleTargetStatus = "acknowledged" | "resolved" | "open";
export type HumanVerdict = "confirmed" | "overridden";

export type TriageRunStatus =
  | "queued"
  | "running"
  | "completed"
  | "escalated"
  | "failed"
  | "timed_out";

export type TimelineStatus =
  | "started"
  | "completed"
  | "skipped"
  | "escalated"
  | "timed_out"
  | "failed";

export interface EvidenceCitation {
  source_type: "runbook" | "mcp_tool" | "log_event";
  source_ref: string;
  excerpt: string;
}

export interface RetrievedRunbookChunk {
  title: string;
  section: string | null;
  source_path: string;
  content: string;
  cosine_similarity: number | null;
  fts_rank: number | null;
  rrf_score: number;
}

export interface McpToolTrace {
  callIndex: number | null;
  toolName: string;
  arguments: Record<string, unknown>;
  output: Record<string, unknown>;
  status: string;
  latencyMs: number | null;
}

export interface PersistedTimelineEvent {
  step: string;
  status: TimelineStatus;
  timestamp: string;
  detail: string;
  metadata: Record<string, unknown>;
}

export interface TriageRunResponse {
  triage_run_id: string;
  incident_id: string;
  fingerprint: string;
  status: TriageRunStatus;
  tool_calls_count: number;
  retrieval_confidence: number | null;
  root_cause: string | null;
  evidence_summary: EvidenceCitation[];
  recommended_actions: string[];
  timeline_events: PersistedTimelineEvent[];
  fallback_reason: string | null;
  started_at: string;
  completed_at: string | null;
  latency_ms: number | null;
  human_verdict: HumanVerdict | null;
  verdict_note: string | null;
  verdict_at: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  estimated_cost_usd: number | null;
  trace_id: string | null;
  created_at: string;
}

export interface ServiceAccuracyMetric {
  service: string;
  runs: number;
  confirmed: number;
  overridden: number;
  accuracy_pct: number | null;
}

export interface MetricsOverviewResponse {
  total_incidents: number;
  total_runs: number;
  completed_runs: number;
  escalated_runs: number;
  timed_out_runs: number;
  median_latency_ms: number | null;
  p95_latency_ms: number | null;
  avg_mcp_tool_calls: number;
  verdicts_total: number;
  verdicts_confirmed: number;
  verdicts_overridden: number;
  confirmed_accuracy_pct: number | null;
  total_input_tokens: number;
  total_output_tokens: number;
  avg_tokens_per_run: number;
  estimated_total_cost_usd: number;
  estimated_avg_cost_usd: number;
  by_service: ServiceAccuracyMetric[];
}

export interface IncidentListItem {
  id: string;
  fingerprint: string;
  title: string;
  service: string;
  environment: string;
  severity: IncidentSeverity;
  status: IncidentStatus;
  event_count: number;
  first_seen_at: string;
  last_seen_at: string;
  acknowledged_at: string | null;
  resolved_at: string | null;
  created_at: string;
  latest_triage_status: TriageRunStatus | null;
  latest_root_cause: string | null;
  latest_fallback_reason: string | null;
  latest_tool_calls_count: number | null;
  latest_retrieval_confidence: number | null;
  human_verdict: HumanVerdict | null;
}

export interface IncidentListFilters {
  limit?: number;
  status?: IncidentStatus | "";
  severity?: IncidentSeverity | "";
  service?: string;
}

export interface IncidentListResponse {
  count: number;
  incidents: IncidentListItem[];
}

export interface IncidentDetailResponse {
  id: string;
  fingerprint: string;
  external_fingerprint: string | null;
  title: string;
  service: string;
  environment: string;
  severity: IncidentSeverity;
  status: IncidentStatus;
  first_seen_at: string;
  last_seen_at: string;
  acknowledged_at: string | null;
  resolved_at: string | null;
  event_count: number;
  created_at: string;
  updated_at: string;
  latest_triage_run: TriageRunResponse | null;
  timeline_events: PersistedTimelineEvent[];
}

export interface IncidentStatusUpdateResponse {
  id: string;
  status: IncidentStatus;
  acknowledged_at: string | null;
  resolved_at: string | null;
  updated_at: string;
}

export interface TriageVerdictResponse {
  triage_run_id: string;
  incident_id: string;
  human_verdict: HumanVerdict;
  verdict_note: string | null;
  verdict_at: string;
}

export interface SimulateScenarioResponse {
  incident_id: string;
  scenario: ScenarioId;
  event_count: number;
  incidents_affected: number;
}

export interface HealthStatusResponse {
  status: "ok" | "degraded";
  database: "up" | "down";
  redis: "up" | "down";
}

export type StreamEventName =
  | "classified"
  | "runbooks_retrieved"
  | "mcp_tool_called"
  | "rca_generated"
  | "escalated"
  | "timed_out"
  | "failed"
  | "done";

export interface LiveTimelineItem {
  id: string;
  streamId?: string;
  eventName: StreamEventName;
  step: string;
  status: string;
  timestamp: string;
  detail: string;
  toolName?: string;
  callIndex?: number;
  latencyMs?: number;
  retrievalConfidence?: number | null;
  chunks?: RetrievedRunbookChunk[];
  toolArguments?: Record<string, unknown>;
  toolOutput?: Record<string, unknown>;
  metadata?: Record<string, unknown>;
}

export interface RcaPresentationState {
  incidentId: string;
  triageRunId: string | null;
  status: TriageRunStatus | "streaming";
  incidentStatus: IncidentStatus | null;
  acknowledgedAt: string | null;
  resolvedAt: string | null;
  replayed: boolean;
  toolCallsCount: number;
  retrievalConfidence: number | null;
  rcaConfidence: number | null;
  rootCause: string | null;
  fallbackReason: string | null;
  evidenceSummary: EvidenceCitation[];
  recommendedActions: string[];
  retrievedChunks: RetrievedRunbookChunk[];
  toolCalls: McpToolTrace[];
  humanVerdict: HumanVerdict | null;
  verdictNote: string | null;
  verdictAt: string | null;
  inputTokens: number | null;
  outputTokens: number | null;
  estimatedCostUsd: number | null;
  traceId: string | null;
  latencyMs: number | null;
}

export const KNOWN_SERVICES: readonly string[] = [
  "checkout-api",
  "session-gateway",
  "edge-proxy",
  "catalog-service",
  "payment-worker",
  "telemetry-ingestor",
] as const;

export const SCENARIO_DEFINITIONS: readonly ScenarioDefinition[] = [
  {
    id: "db_pool_exhaustion",
    label: "DB Pool Exhaustion",
    service: "checkout-api",
    summary: "asyncpg Lock:tuple contention + 503",
  },
  {
    id: "redis_oom",
    label: "Redis OOM",
    service: "session-gateway",
    summary: "maxmemory noeviction + missing TTL",
  },
  {
    id: "bad_deploy_502",
    label: "Bad Deploy 502",
    service: "edge-proxy",
    summary: "catalog-service v2.48.0 startup crash",
  },
  {
    id: "dns_timeout",
    label: "DNS Timeout",
    service: "payment-worker",
    summary: "CoreDNS 10.96.0.10:53 gaierror",
  },
  {
    id: "decoy_anomaly",
    label: "Decoy Anomaly — Expect Escalation",
    service: "telemetry-ingestor",
    summary: "OpaqueSubsystemError 0x7F3A (no runbook)",
    isDecoy: true,
  },
] as const;
