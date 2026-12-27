"use client";

import { StatusBadge } from "@/components/StatusBadge";
import {
  SCENARIO_DEFINITIONS,
  type HealthStatusResponse,
  type ScenarioId,
} from "@/types/triage";

interface SimulatorBarProps {
  activeScenario: ScenarioId | null;
  isSimulating: boolean;
  isStreaming: boolean;
  health: HealthStatusResponse | null;
  onSimulate: (scenario: ScenarioId) => void;
}

export function SimulatorBar({
  activeScenario,
  isSimulating,
  isStreaming,
  health,
  onSimulate,
}: SimulatorBarProps) {
  return (
    <section className="rounded-xl border border-slate-800/90 bg-slate-900/70 p-4 shadow-lg shadow-black/30">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-base font-semibold tracking-tight text-slate-100 sm:text-lg">
            Incident &amp; Log Triage Simulator
          </h1>
          <p className="text-xs text-slate-400">
            Ingest synthetic production log bursts into Neon + Upstash Redis and
            stream bounded LangGraph + Read-Only MCP diagnostics live.
          </p>
        </div>
        <div className="flex items-center gap-2 text-xs">
          <span className="text-slate-500">Backend:</span>
          {health ? (
            <StatusBadge
              status={health.status}
              labelOverride={`API ${health.status} · PG ${health.database} · Redis ${health.redis}`}
            />
          ) : (
            <StatusBadge status="open" labelOverride="API status unchecked" />
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
        {SCENARIO_DEFINITIONS.map((scenario) => {
          const isRunningThis = isSimulating && activeScenario === scenario.id;
          const isSelected = activeScenario === scenario.id;
          const baseClasses = scenario.isDecoy
            ? "border-amber-500/35 bg-amber-950/20 hover:border-amber-400/60 hover:bg-amber-950/40"
            : "border-slate-700/80 bg-slate-950/70 hover:border-sky-500/60 hover:bg-slate-800/70";
          const selectedRing = isSelected
            ? scenario.isDecoy
              ? "ring-1 ring-amber-400/70 border-amber-400/70"
              : "ring-1 ring-sky-400/70 border-sky-400/70"
            : "";

          return (
            <button
              key={scenario.id}
              type="button"
              disabled={isSimulating}
              onClick={() => onSimulate(scenario.id)}
              className={`group flex flex-col items-start justify-between rounded-lg border px-3 py-2.5 text-left transition-all disabled:cursor-not-allowed disabled:opacity-60 ${baseClasses} ${selectedRing}`}
            >
              <div className="flex w-full items-center justify-between gap-2">
                <span className="font-mono text-[11px] font-medium text-slate-400">
                  {scenario.service}
                </span>
                {isRunningThis ? (
                  <span className="h-2 w-2 animate-ping rounded-full bg-sky-400" />
                ) : isSelected && isStreaming ? (
                  <span className="h-2 w-2 animate-pulse rounded-full bg-emerald-400" />
                ) : null}
              </div>
              <span
                className={`mt-1 text-sm font-semibold ${
                  scenario.isDecoy ? "text-amber-200" : "text-slate-100"
                }`}
              >
                {scenario.label}
              </span>
              <span className="mt-0.5 line-clamp-1 text-[11px] text-slate-400">
                {scenario.summary}
              </span>
            </button>
          );
        })}
      </div>
    </section>
  );
}
