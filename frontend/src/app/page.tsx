import { Suspense } from "react";

import { TriageDashboard } from "@/components/TriageDashboard";

export default function HomePage() {
  return (
    <main className="flex min-h-screen flex-col bg-slate-950">
      <Suspense
        fallback={
          <div className="mx-auto flex w-full max-w-7xl flex-1 items-center justify-center p-8 font-mono text-xs text-slate-400">
            Loading Incident &amp; Log Triage Dashboard...
          </div>
        }
      >
        <TriageDashboard />
      </Suspense>
    </main>
  );
}
