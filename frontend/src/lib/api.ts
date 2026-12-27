import type {
  HealthStatusResponse,
  HumanVerdict,
  IncidentDetailResponse,
  IncidentListFilters,
  IncidentListResponse,
  IncidentStatusUpdateResponse,
  LifecycleTargetStatus,
  MetricsOverviewResponse,
  ScenarioId,
  SimulateScenarioResponse,
  TriageVerdictResponse,
} from "@/types/triage";

const DEFAULT_API_BASE_URL = "http://localhost:8000";

export function getApiBaseUrl(): string {
  const configured = process.env.NEXT_PUBLIC_API_BASE_URL?.trim();
  const base = configured && configured.length > 0 ? configured : DEFAULT_API_BASE_URL;
  return base.replace(/\/+$/, "");
}

export function buildStreamUrl(incidentId: string): string {
  return `${getApiBaseUrl()}/api/v1/incidents/${encodeURIComponent(incidentId)}/stream`;
}

async function readErrorDetail(response: Response): Promise<string> {
  try {
    const payload = (await response.json()) as { detail?: unknown };
    if (typeof payload.detail === "string" && payload.detail.trim().length > 0) {
      if (response.status === 429) {
        const retryAfter = response.headers.get("retry-after");
        return retryAfter
          ? `${payload.detail} (retry after ${retryAfter}s)`
          : payload.detail;
      }
      return payload.detail;
    }
  } catch {
    // Ignore JSON parse failures on non-JSON error bodies.
  }
  return `Request failed with HTTP ${response.status}`;
}

export async function fetchIncidents(
  filters: IncidentListFilters | number = 20,
  signal?: AbortSignal,
): Promise<IncidentListResponse> {
  const normalized: IncidentListFilters =
    typeof filters === "number" ? { limit: filters } : filters;
  const boundedLimit = Math.min(50, Math.max(1, Math.trunc(normalized.limit ?? 20)));
  const params = new URLSearchParams({ limit: String(boundedLimit) });
  if (normalized.status) {
    params.set("status", normalized.status);
  }
  if (normalized.severity) {
    params.set("severity", normalized.severity);
  }
  if (normalized.service && normalized.service.trim().length > 0) {
    params.set("service", normalized.service.trim());
  }

  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/incidents?${params.toString()}`,
    {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal,
    },
  );
  if (!response.ok) {
    throw new Error(await readErrorDetail(response));
  }
  return (await response.json()) as IncidentListResponse;
}

export async function fetchIncidentDetail(
  incidentId: string,
  signal?: AbortSignal,
): Promise<IncidentDetailResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/incidents/${encodeURIComponent(incidentId)}`,
    {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal,
    },
  );
  if (!response.ok) {
    throw new Error(await readErrorDetail(response));
  }
  return (await response.json()) as IncidentDetailResponse;
}

export async function simulateScenario(
  scenario: ScenarioId,
): Promise<SimulateScenarioResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/simulate/${encodeURIComponent(scenario)}`,
    {
      method: "POST",
      headers: { Accept: "application/json" },
      cache: "no-store",
    },
  );
  if (!response.ok) {
    throw new Error(await readErrorDetail(response));
  }
  return (await response.json()) as SimulateScenarioResponse;
}

export async function updateIncidentStatus(
  incidentId: string,
  status: LifecycleTargetStatus,
): Promise<IncidentStatusUpdateResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/incidents/${encodeURIComponent(incidentId)}/status`,
    {
      method: "PATCH",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify({ status }),
      cache: "no-store",
    },
  );
  if (!response.ok) {
    throw new Error(await readErrorDetail(response));
  }
  return (await response.json()) as IncidentStatusUpdateResponse;
}

export async function submitIncidentVerdict(
  incidentId: string,
  verdict: HumanVerdict,
  note?: string,
): Promise<TriageVerdictResponse> {
  const cleanedNote = note?.trim() ? note.trim() : null;
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/incidents/${encodeURIComponent(incidentId)}/verdict`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify({ verdict, note: cleanedNote }),
      cache: "no-store",
    },
  );
  if (!response.ok) {
    throw new Error(await readErrorDetail(response));
  }
  return (await response.json()) as TriageVerdictResponse;
}

export async function fetchMetricsOverview(
  signal?: AbortSignal,
): Promise<MetricsOverviewResponse> {
  const response = await fetch(`${getApiBaseUrl()}/api/v1/metrics/overview`, {
    method: "GET",
    headers: { Accept: "application/json" },
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    throw new Error(await readErrorDetail(response));
  }
  return (await response.json()) as MetricsOverviewResponse;
}

export async function fetchHealthStatus(
  signal?: AbortSignal,
): Promise<HealthStatusResponse | null> {
  try {
    const response = await fetch(`${getApiBaseUrl()}/healthz`, {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal,
    });
    if (!response.ok && response.status !== 503) {
      return null;
    }
    return (await response.json()) as HealthStatusResponse;
  } catch {
    return null;
  }
}
