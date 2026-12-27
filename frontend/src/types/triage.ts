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
export type IncidentStatus = "open" | "triaging" | "resolved" | "escalated";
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
  created_at: string;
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
  created_at: string;
  latest_triage_status: TriageRunStatus | null;
  latest_root_cause: string | null;
  latest_fallback_reason: string | null;
  latest_tool_calls_count: number | null;
  latest_retrieval_confidence: number | null;
}

export interface IncidentListResponse {
  count: number;
  incidents: IncidentListItem[];
}

export interface IncidentDetailResponse {
  id: string;
  fingerprint: string;
  title: string;
  service: string;
  environment: string;
  severity: IncidentSeverity;
  status: IncidentStatus;
  first_seen_at: string;
  last_seen_at: string;
  event_count: number;
  created_at: string;
  updated_at: string;
  latest_triage_run: TriageRunResponse | null;
  timeline_events: PersistedTimelineEvent[];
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
  eventName: StreamEventName;
  step: string;
  status: string;
  timestamp: string;
  detail: string;
  toolName?: string;
  callIndex?: number;
  latencyMs?: number;
  retrievalConfidence?: number | null;
  metadata?: Record<string, unknown>;
}

export interface RcaPresentationState {
  incidentId: string;
  triageRunId: string | null;
  status: TriageRunStatus | "streaming";
  replayed: boolean;
  toolCallsCount: number;
  retrievalConfidence: number | null;
  rcaConfidence: number | null;
  rootCause: string | null;
  fallbackReason: string | null;
  evidenceSummary: EvidenceCitation[];
  recommendedActions: string[];
  latencyMs: number | null;
}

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
