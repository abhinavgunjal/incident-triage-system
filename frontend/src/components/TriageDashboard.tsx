"use client";

import { useCallback, useEffect, useState } from "react";

import { IncidentsSidebar } from "@/components/IncidentsSidebar";
import { RcaCard } from "@/components/RcaCard";
import { SimulatorBar } from "@/components/SimulatorBar";
import { TriageTimeline } from "@/components/TriageTimeline";
import { useTriageStream } from "@/hooks/useTriageStream";
import {
  fetchHealthStatus,
  fetchIncidents,
  simulateScenario,
} from "@/lib/api";
import type {
  HealthStatusResponse,
  IncidentListItem,
  ScenarioId,
} from "@/types/triage";

export function TriageDashboard() {
  const [incidents, setIncidents] = useState<IncidentListItem[]>([]);
  const [isLoadingIncidents, setIsLoadingIncidents] = useState(true);
  const [incidentsError, setIncidentsError] = useState<string | null>(null);
  const [health, setHealth] = useState<HealthStatusResponse | null>(null);

  const [activeScenario, setActiveScenario] = useState<ScenarioId | null>(null);
  const [isSimulating, setIsSimulating] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const refreshIncidents = useCallback(async (signal?: AbortSignal) => {
    try {
      const response = await fetchIncidents(20, signal);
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
  }, []);

  const handleManualRefresh = useCallback(() => {
    setIsLoadingIncidents(true);
    void refreshIncidents();
  }, [refreshIncidents]);

  const {
    selectedIncidentId,
    timeline,
    rca,
    isStreaming,
    streamError,
    openIncidentStream,
  } = useTriageStream({
    onComplete: () => {
      void refreshIncidents();
    },
  });

  useEffect(() => {
    const controller = new AbortController();

    async function loadInitial() {
      const [healthResult] = await Promise.all([
        fetchHealthStatus(controller.signal),
        refreshIncidents(controller.signal),
      ]);
      if (!controller.signal.aborted) {
        setHealth(healthResult);
      }
    }

    void loadInitial();
    return () => controller.abort();
  }, [refreshIncidents]);

  const handleSimulate = useCallback(
    async (scenario: ScenarioId) => {
      setActionError(null);
      setActiveScenario(scenario);
      setIsSimulating(true);
      try {
        const result = await simulateScenario(scenario);
        openIncidentStream(result.incident_id, { replayed: false });
        void refreshIncidents();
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
    [openIncidentStream, refreshIncidents],
  );

  const handleSelectIncident = useCallback(
    (incidentId: string) => {
      setActionError(null);
      setActiveScenario(null);
      openIncidentStream(incidentId, { replayed: false });
    },
    [openIncidentStream],
  );

  const combinedBannerError = actionError ?? streamError;

  return (
    <div className="mx-auto flex w-full max-w-7xl flex-1 flex-col gap-4 px-4 py-5 sm:px-6">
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
            selectedIncidentId={selectedIncidentId}
            isLoading={isLoadingIncidents}
            errorMessage={incidentsError}
            onSelectIncident={handleSelectIncident}
            onRefresh={handleManualRefresh}
          />
        </div>

        <div className="grid grid-cols-1 gap-4 lg:col-span-8 lg:grid-cols-2">
          <TriageTimeline
            items={timeline}
            toolCallsCount={rca?.toolCallsCount ?? 0}
            isStreaming={isStreaming}
            replayed={rca?.replayed ?? false}
            selectedIncidentId={selectedIncidentId}
          />
          <RcaCard rca={rca} />
        </div>
      </div>
    </div>
  );
}
