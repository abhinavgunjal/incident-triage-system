"use client";

interface StatusBadgeProps {
  status: string;
  labelOverride?: string;
}

const STATUS_STYLES: Record<string, string> = {
  completed: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  confirmed: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  ok: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  up: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  escalated: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  overridden: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  acknowledged: "border-indigo-500/40 bg-indigo-500/15 text-indigo-300",
  timed_out: "border-rose-500/40 bg-rose-500/15 text-rose-300",
  failed: "border-rose-500/40 bg-rose-500/15 text-rose-300",
  degraded: "border-rose-500/40 bg-rose-500/15 text-rose-300",
  triaging: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  streaming: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  running: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  open: "border-slate-600/70 bg-slate-800/80 text-slate-300",
  queued: "border-slate-600/70 bg-slate-800/80 text-slate-300",
  resolved: "border-emerald-700/40 bg-emerald-950/50 text-emerald-400",
  sev1: "border-rose-500/40 bg-rose-500/15 text-rose-300",
  sev2: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  sev3: "border-slate-600/70 bg-slate-800 text-slate-300",
  sev4: "border-slate-700 bg-slate-900 text-slate-400",
};

export function StatusBadge({ status, labelOverride }: StatusBadgeProps) {
  const normalized = status.toLowerCase();
  const style =
    STATUS_STYLES[normalized] ??
    "border-slate-700 bg-slate-800/80 text-slate-300";

  return (
    <span
      className={`inline-flex items-center rounded-md border px-2 py-0.5 font-mono text-[11px] font-medium uppercase tracking-wide ${style}`}
    >
      {labelOverride ?? status}
    </span>
  );
}
