"use client";

import { useCallback, useEffect, useState } from "react";

import { IncidentsSidebar } from "@/components/IncidentsSidebar";
import { MetricsBar } from "@/components/MetricsBar";
import { RcaCard } from "@/components/RcaCard";
import { SimulatorBar } from "@/components/SimulatorBar";
import { TriageTimeline } from "@/components/TriageTimeline";
import { useTriageStream } from "@/hooks/useTriageStream";
import {
  fetchHealthStatus,
  fetchIncidents,
  fetchMetricsOverview,
  simulateScenario,
  submitIncidentVerdict,
  updateIncidentStatus,
} from "@/lib/api";
import type {
  HealthStatusResponse,
  HumanVerdict,
  IncidentListFilters,
  IncidentListItem,
  LifecycleTargetStatus,
  MetricsOverviewResponse,
  ScenarioId,
} from "@/types/triage";

export function TriageDashboard() {
  const [incidents, setIncidents] = useState<IncidentListItem[]>([]);
  const [filters, setFilters] = useState<IncidentListFilters>({
    limit: 20,
    status: "",
    severity: "",
    service: "",
  });
  const [isLoadingIncidents, setIsLoadingIncidents] = useState(true);
  const [incidentsError, setIncidentsError] = useState<string | null>(null);
  const [health, setHealth] = useState<HealthStatusResponse | null>(null);
  const [metrics, setMetrics] = useState<MetricsOverviewResponse | null>(null);
  const [isLoadingMetrics, setIsLoadingMetrics] = useState(true);

  const [activeScenario, setActiveScenario] = useState<ScenarioId | null>(null);
  const [isSimulating, setIsSimulating] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const refreshMetrics = useCallback(async (signal?: AbortSignal) => {
    try {
      const overview = await fetchMetricsOverview(signal);
      if (!signal?.aborted) {
        setMetrics(overview);
      }
    } catch {
      // Metrics strip degrades gracefully if DB is temporarily unreachable.
    } finally {
      if (!signal?.aborted) {
        setIsLoadingMetrics(false);
      }
    }
  }, []);

  const refreshIncidents = useCallback(
    async (activeFilters: IncidentListFilters, signal?: AbortSignal) => {
      try {
        const response = await fetchIncidents(activeFilters, signal);
        if (!signal?.aborted) {
          setIncidents(response.incidents);
          setIncidentsError(null);
        }
      } catch (error) {
        if (signal?.aborted) {
          return;
        }
        setIncidentsError(
          error instanceof Error ? error.message : "Failed to load incidents.",
        );
      } finally {
        if (!signal?.aborted) {
          setIsLoadingIncidents(false);
        }
      }
    },
    [],
  );

  const handleManualRefresh = useCallback(() => {
    setIsLoadingIncidents(true);
    void refreshIncidents(filters);
  }, [filters, refreshIncidents]);

  const handleChangeFilters = useCallback(
    (nextFilters: IncidentListFilters) => {
      setFilters(nextFilters);
      setIsLoadingIncidents(true);
      void refreshIncidents(nextFilters);
    },
    [refreshIncidents],
  );

  const {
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
  } = useTriageStream({
    onComplete: () => {
      void refreshIncidents(filters);
      void refreshMetrics();
    },
  });

  useEffect(() => {
    const controller = new AbortController();

    async function loadInitial() {
      const [healthResult] = await Promise.all([
        fetchHealthStatus(controller.signal),
        refreshIncidents({ limit: 20 }, controller.signal),
        refreshMetrics(controller.signal),
      ]);
      if (!controller.signal.aborted) {
        setHealth(healthResult);
      }
    }

    void loadInitial();
    return () => controller.abort();
  }, [refreshIncidents, refreshMetrics]);

  const handleSimulate = useCallback(
    async (scenario: ScenarioId) => {
      setActionError(null);
      setActiveScenario(scenario);
      setIsSimulating(true);
      try {
        const result = await simulateScenario(scenario);
        openIncidentStream(result.incident_id, { replayed: false });
        void refreshIncidents(filters);
      } catch (error) {
        setActionError(
          error instanceof Error
            ? error.message
            : `Failed to simulate scenario ${scenario}.`,
        );
      } finally {
        setIsSimulating(false);
      }
    },
    [filters, openIncidentStream, refreshIncidents],
  );

  const handleSelectIncident = useCallback(
    (incidentId: string) => {
      setActionError(null);
      setActiveScenario(null);
      openIncidentStream(incidentId, { replayed: false });
    },
    [openIncidentStream],
  );

  const handleUpdateLifecycle = useCallback(
    async (incidentId: string, targetStatus: LifecycleTargetStatus) => {
      setActionError(null);
      try {
        const updated = await updateIncidentStatus(incidentId, targetStatus);
        applyLifecycleUpdate({
          incidentId,
          status: updated.status,
          acknowledgedAt: updated.acknowledged_at,
          resolvedAt: updated.resolved_at,
        });
        void refreshIncidents(filters);
      } catch (error) {
        setActionError(
          error instanceof Error ? error.message : "Failed to update status.",
        );
      }
    },
    [applyLifecycleUpdate, filters, refreshIncidents],
  );

  const handleSubmitVerdict = useCallback(
    async (incidentId: string, verdict: HumanVerdict, note?: string) => {
      setActionError(null);
      try {
        const saved = await submitIncidentVerdict(incidentId, verdict, note);
        applyVerdictUpdate({
          incidentId,
          verdict: saved.human_verdict,
          note: saved.verdict_note,
          verdictAt: saved.verdict_at,
        });
        void refreshIncidents(filters);
        void refreshMetrics();
      } catch (error) {
        setActionError(
          error instanceof Error ? error.message : "Failed to record verdict.",
        );
      }
    },
    [applyVerdictUpdate, filters, refreshIncidents, refreshMetrics],
  );

  const combinedBannerError = actionError ?? streamError;

  return (
    <div className="mx-auto flex w-full max-w-7xl flex-1 flex-col gap-4 px-4 py-5 sm:px-6">
      <MetricsBar metrics={metrics} isLoading={isLoadingMetrics} />

      <SimulatorBar
        activeScenario={activeScenario}
        isSimulating={isSimulating}
        isStreaming={isStreaming}
        health={health}
        onSimulate={(scenario) => {
          void handleSimulate(scenario);
        }}
      />

      {combinedBannerError ? (
        <div
          role="alert"
          className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-4 py-2.5 text-xs text-rose-200"
        >
          {combinedBannerError}
        </div>
      ) : null}

      <div className="grid flex-1 grid-cols-1 gap-4 lg:grid-cols-12">
        <div className="lg:col-span-4">
          <IncidentsSidebar
            incidents={incidents}
            filters={filters}
            selectedIncidentId={selectedIncidentId}
            isLoading={isLoadingIncidents}
            errorMessage={incidentsError}
            onSelectIncident={handleSelectIncident}
            onChangeFilters={handleChangeFilters}
            onRefresh={handleManualRefresh}
          />
        </div>

        <div className="grid grid-cols-1 gap-4 lg:col-span-8 lg:grid-cols-2">
          <TriageTimeline
            items={timeline}
            toolCallsCount={rca?.toolCallsCount ?? 0}
            isStreaming={isStreaming}
            canResume={canResume}
            replayed={rca?.replayed ?? false}
            selectedIncidentId={selectedIncidentId}
            onStop={stopStream}
            onResume={resumeStream}
          />
          <RcaCard
            rca={rca}
            onUpdateStatus={handleUpdateLifecycle}
            onSubmitVerdict={handleSubmitVerdict}
          />
        </div>
      </div>
    </div>
  );
}
