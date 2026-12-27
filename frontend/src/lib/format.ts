export function formatClockTime(isoTimestamp?: string | null): string {
  if (!isoTimestamp) {
    return "--:--:--";
  }
  const parsed = new Date(isoTimestamp);
  if (Number.isNaN(parsed.getTime())) {
    return isoTimestamp;
  }
  return parsed.toISOString().slice(11, 23) + "Z";
}

export function formatConfidencePct(score?: number | null): string {
  if (score === null || score === undefined || Number.isNaN(score)) {
    return "N/A";
  }
  return `${Math.round(Math.min(1, Math.max(0, score)) * 100)}%`;
}

export function formatLatencyMs(latencyMs?: number | null): string {
  if (latencyMs === null || latencyMs === undefined || Number.isNaN(latencyMs)) {
    return "—";
  }
  if (latencyMs < 1000) {
    return `${Math.round(latencyMs)} ms`;
  }
  return `${(latencyMs / 1000).toFixed(2)} s`;
}
