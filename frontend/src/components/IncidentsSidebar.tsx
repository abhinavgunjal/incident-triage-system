"use client";

import { StatusBadge } from "@/components/StatusBadge";
import { formatClockTime } from "@/lib/format";
import type { IncidentListItem } from "@/types/triage";

interface IncidentsSidebarProps {
  incidents: IncidentListItem[];
  selectedIncidentId: string | null;
  isLoading: boolean;
  errorMessage: string | null;
  onSelectIncident: (incidentId: string) => void;
  onRefresh: () => void;
}

export function IncidentsSidebar({
  incidents,
  selectedIncidentId,
  isLoading,
  errorMessage,
  onSelectIncident,
  onRefresh,
}: IncidentsSidebarProps) {
  return (
    <aside className="flex flex-col rounded-xl border border-slate-800/90 bg-slate-900/70 p-4 shadow-lg shadow-black/30 lg:max-h-[calc(100vh-14rem)]">
      <div className="mb-3 flex items-center justify-between gap-2 border-b border-slate-800 pb-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">
            Recent Incidents
          </h2>
          <p className="text-[11px] text-slate-400">
            Deduplicated bursts ({incidents.length})
          </p>
        </div>
        <button
          type="button"
          onClick={onRefresh}
          disabled={isLoading}
          className="rounded-md border border-slate-700 bg-slate-950/80 px-2.5 py-1 font-mono text-[11px] text-slate-300 transition hover:border-slate-500 hover:text-white disabled:opacity-50"
        >
          {isLoading ? "Syncing..." : "Refresh"}
        </button>
      </div>

      {errorMessage ? (
        <div className="mb-3 rounded-lg border border-rose-500/40 bg-rose-500/10 p-2.5 text-xs text-rose-200">
          {errorMessage}
        </div>
      ) : null}

      <div className="flex-1 space-y-2 overflow-y-auto pr-1">
        {incidents.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-800 bg-slate-950/40 p-4 text-center text-xs text-slate-400">
            {isLoading
              ? "Loading incidents..."
              : "No incidents recorded yet. Simulate one above."}
          </div>
        ) : (
          incidents.map((inc) => {
            const selected = inc.id === selectedIncidentId;
            const displayStatus = inc.latest_triage_status ?? inc.status;
            const summaryText =
              inc.latest_root_cause ?? inc.latest_fallback_reason ?? inc.title;

            return (
              <button
                key={inc.id}
                type="button"
                onClick={() => onSelectIncident(inc.id)}
                className={`w-full rounded-lg border p-3 text-left transition ${
                  selected
                    ? "border-sky-500/70 bg-sky-950/25 ring-1 ring-sky-500/40"
                    : "border-slate-800 bg-slate-950/65 hover:border-slate-700 hover:bg-slate-800/60"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-mono text-[11px] font-semibold text-slate-200">
                    {inc.service}
                  </span>
                  <div className="flex items-center gap-1.5">
                    <StatusBadge status={inc.severity} />
                    <StatusBadge status={displayStatus} />
                  </div>
                </div>

                <p className="mt-1.5 line-clamp-2 text-xs leading-snug text-slate-300">
                  {summaryText}
                </p>

                <div className="mt-2 flex items-center justify-between font-mono text-[10px] text-slate-500">
                  <span>{inc.event_count} events clustered</span>
                  <span>{formatClockTime(inc.last_seen_at)}</span>
                </div>
              </button>
            );
          })
        )}
      </div>
    </aside>
  );
}
