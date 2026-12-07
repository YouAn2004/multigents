import { useCallback, useEffect, useMemo, useState } from "react";
import {
  createRun,
  getHealth,
  getRunDetail,
  listBenchmarks,
  listRuns,
  submitDecision,
  subscribeRunEvents,
} from "./api";
import { PipelineTimeline } from "./components/PipelineTimeline";
import { ReviewPanel } from "./components/ReviewPanel";
import { Sidebar } from "./components/Sidebar";
import type {
  BenchmarkCase,
  HealthResponse,
  HumanAction,
  RunConfig,
  RunDetailResponse,
  RunRecord,
  TraceEvent,
} from "./types";

const STATE_TRANSITION_EVENTS = new Set([
  "node_exit",
  "verification_passed",
  "verification_failed",
  "pause_infra",
  "escalate",
  "unreproducible",
  "human_decision",
  "node_error",
]);

function eventSignature(ev: TraceEvent): string {
  return `${ev.timestamp}|${ev.node}|${ev.event_type}|${ev.message}`;
}

function mergeEvents(existing: TraceEvent[], incoming: TraceEvent): TraceEvent[] {
  const sig = eventSignature(incoming);
  if (existing.some((ev) => eventSignature(ev) === sig)) {
    return existing;
  }
  return [...existing, incoming];
}

function formatDiagnosis(run: RunDetailResponse): string | null {
  const parts: string[] = [];
  if (run.plan?.root_cause) {
    parts.push(`Root cause: ${run.plan.root_cause}`);
  }
  if (run.plan?.strategy) {
    parts.push(`Strategy: ${run.plan.strategy}`);
  }
  if (run.triage_report?.symptom_summary) {
    parts.push(`Symptom: ${run.triage_report.symptom_summary}`);
  }
  if (run.last_error?.message) {
    parts.push(`Latest error (${run.last_error.error_type}): ${run.last_error.message}`);
  }
  return parts.length > 0 ? parts.join("\n\n") : null;
}

export default function App() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [benchmarks, setBenchmarks] = useState<BenchmarkCase[]>([]);
  const [runs, setRuns] = useState<RunRecord[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [selectedRun, setSelectedRun] = useState<RunDetailResponse | null>(null);
  const [events, setEvents] = useState<TraceEvent[]>([]);
  const [isLaunching, setIsLaunching] = useState(false);
  const [isDeciding, setIsDeciding] = useState(false);
  const [launchError, setLaunchError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const refreshAll = useCallback(async (preferredRunId?: string) => {
    const [healthResult, benchmarkResult, runsResult] = await Promise.allSettled([
      getHealth(),
      listBenchmarks(),
      listRuns(),
    ]);

    if (healthResult.status === "fulfilled") {
      setHealth(healthResult.value);
    }
    if (benchmarkResult.status === "fulfilled") {
      setBenchmarks(benchmarkResult.value);
    }
    if (runsResult.status === "fulfilled") {
      const loadedRuns = runsResult.value;
      setRuns(loadedRuns);
      setSelectedRunId((prev) => {
        if (preferredRunId) {
          return preferredRunId;
        }
        if (prev && loadedRuns.some((r) => r.run_id === prev)) {
          return prev;
        }
        return loadedRuns[0]?.run_id ?? null;
      });
    }
  }, []);

  const refreshSelectedRun = useCallback(async (runId: string) => {
    try {
      const detail = await getRunDetail(runId);
      setSelectedRun(detail);
      setEvents(detail.events);
    } catch (error) {
      setActionError(
        error instanceof Error ? error.message : "Failed to load run details"
      );
    }
  }, []);

  useEffect(() => {
    void refreshAll();
    const healthTimer = window.setInterval(() => {
      void getHealth().then(setHealth).catch(() => undefined);
    }, 15000);
    return () => {
      window.clearInterval(healthTimer);
    };
  }, [refreshAll]);

  const selectedRunSummary = useMemo(
    () => runs.find((r) => r.run_id === selectedRunId) ?? null,
    [runs, selectedRunId]
  );

  const selectedRunStatus =
    selectedRun?.run_id === selectedRunId
      ? selectedRun.status
      : selectedRunSummary?.status;

  const isSelectedRunActive =
    selectedRunStatus === "QUEUED" || selectedRunStatus === "RUNNING";

  const hasAnyActiveRun = useMemo(
    () => runs.some((r) => r.status === "QUEUED" || r.status === "RUNNING"),
    [runs]
  );

  useEffect(() => {
    if (!selectedRunId) {
      setSelectedRun(null);
      setEvents([]);
      return;
    }

    let cancelled = false;
    setActionError(null);

    void getRunDetail(selectedRunId)
      .then((detail) => {
        if (cancelled) {
          return;
        }
        setSelectedRun(detail);
        setEvents(detail.events);
        setRuns((prev) =>
          prev.map((item) => (item.run_id === detail.run_id ? detail : item))
        );
      })
      .catch((error) => {
        if (cancelled) {
          return;
        }
        setActionError(
          error instanceof Error ? error.message : "Failed to load run details"
        );
      });

    return () => {
      cancelled = true;
    };
  }, [selectedRunId]);

  useEffect(() => {
    if (!selectedRunId || !isSelectedRunActive) {
      return;
    }

    let cancelled = false;
    let refreshTimer: number | null = null;
    let detailInFlight = false;
    let detailQueued = false;

    const syncDetail = () => {
      if (cancelled) {
        return;
      }
      if (detailInFlight) {
        detailQueued = true;
        return;
      }
      detailInFlight = true;
      void getRunDetail(selectedRunId)
        .then((detail) => {
          if (cancelled) {
            return;
          }
          setSelectedRun(detail);
          setEvents((prev) => {
            let merged = detail.events;
            for (const ev of prev) {
              merged = mergeEvents(merged, ev);
            }
            return merged;
          });
          setRuns((prev) =>
            prev.map((item) => (item.run_id === detail.run_id ? detail : item))
          );
        })
        .catch(() => undefined)
        .finally(() => {
          detailInFlight = false;
          if (detailQueued && !cancelled) {
            detailQueued = false;
            syncDetail();
          }
        });
    };

    const scheduleTransitionRefresh = () => {
      if (cancelled || refreshTimer !== null) {
        return;
      }
      refreshTimer = window.setTimeout(() => {
        refreshTimer = null;
        syncDetail();
      }, 150);
    };

    const unsubscribe = subscribeRunEvents(
      selectedRunId,
      (incoming) => {
        if (cancelled) {
          return;
        }
        setEvents((prev) => mergeEvents(prev, incoming));
        if (STATE_TRANSITION_EVENTS.has(incoming.event_type.trim().toLowerCase())) {
          scheduleTransitionRefresh();
        }
      },
      () => undefined,
      () => {
        if (cancelled) {
          return;
        }
        if (refreshTimer !== null) {
          window.clearTimeout(refreshTimer);
          refreshTimer = null;
        }
        syncDetail();
      }
    );

    return () => {
      cancelled = true;
      if (refreshTimer !== null) {
        window.clearTimeout(refreshTimer);
        refreshTimer = null;
      }
      unsubscribe();
    };
  }, [selectedRunId, isSelectedRunActive]);

  useEffect(() => {
    if (!hasAnyActiveRun) {
      return;
    }

    const pollTimer = window.setInterval(() => {
      void listRuns().then(setRuns).catch(() => undefined);
      if (selectedRunId && isSelectedRunActive) {
        void refreshSelectedRun(selectedRunId);
      }
    }, 3000);

    return () => {
      window.clearInterval(pollTimer);
    };
  }, [hasAnyActiveRun, selectedRunId, isSelectedRunActive, refreshSelectedRun]);

  const handleCreateRun = async (config: RunConfig) => {
    setIsLaunching(true);
    setLaunchError(null);
    try {
      const created = await createRun(config);
      await refreshAll(created.run_id);
      await refreshSelectedRun(created.run_id);
    } catch (error) {
      setLaunchError(
        error instanceof Error ? error.message : "Failed to launch pipeline run"
      );
    } finally {
      setIsLaunching(false);
    }
  };

  const handleDecision = async (action: HumanAction): Promise<boolean> => {
    if (!selectedRun) {
      return false;
    }
    setIsDeciding(true);
    setActionError(null);
    try {
      await submitDecision(selectedRun.run_id, action);
      await Promise.all([
        refreshAll(selectedRun.run_id),
        refreshSelectedRun(selectedRun.run_id),
      ]);
      return true;
    } catch (error) {
      setActionError(
        error instanceof Error ? error.message : "Failed to submit human decision"
      );
      return false;
    } finally {
      setIsDeciding(false);
    }
  };

  const diagnosis = useMemo(
    () => (selectedRun ? formatDiagnosis(selectedRun) : null),
    [selectedRun]
  );

  return (
    <div className="flex min-h-screen flex-col bg-[#141415] text-[#ededed] lg:h-screen lg:flex-row lg:overflow-hidden">
      <Sidebar
        health={health}
        benchmarks={benchmarks}
        runs={runs}
        selectedRunId={selectedRunId}
        onSelectRun={(runId) => setSelectedRunId(runId)}
        onCreateRun={handleCreateRun}
        isSubmitting={isLaunching}
        errorMessage={launchError}
      />

      <main className="flex-1 overflow-y-auto p-6">
        {selectedRun ? (
          <div className="mx-auto max-w-[1440px] space-y-6">
            <header className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-white/[0.08] bg-[#19191b] px-5 py-3">
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className="font-mono text-sm font-medium text-[#ededed]">
                    {selectedRun.run_id}
                  </span>
                  <span className="rounded border border-white/[0.10] bg-[#141415] px-2 py-0.5 font-mono text-[11px] text-[#a1a1a6]">
                    {selectedRun.model}
                  </span>
                </div>
                <p className="mt-1 truncate font-mono text-xs text-[#85858b]">
                  {selectedRun.config.repo_path}
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-4 font-mono text-xs tabular-nums">
                <span className="text-[#85858b]">
                  Repairs{" "}
                  <span className="font-medium text-[#ededed]">
                    {selectedRun.repair_attempt}/{selectedRun.config.budget.max_repair_attempts}
                  </span>
                </span>
                <span className="h-3 w-px bg-white/[0.08]" aria-hidden="true" />
                <span className="text-[#85858b]">
                  Revisions{" "}
                  <span className="font-medium text-[#ededed]">
                    {selectedRun.revision_round}/{selectedRun.config.budget.max_revision_rounds}
                  </span>
                </span>
                <span className="h-3 w-px bg-white/[0.08]" aria-hidden="true" />
                <span className="text-[#85858b]">
                  Duration{" "}
                  <span className="font-medium text-[#ededed]">
                    {selectedRun.duration_ms} ms
                  </span>
                </span>
              </div>
            </header>

            {actionError && (
              <div className="rounded-lg border border-[#e5484d]/30 bg-[#e5484d]/10 px-4 py-3 text-xs text-[#f39a9d]">
                {actionError}
              </div>
            )}

            <PipelineTimeline
              status={selectedRun.status}
              events={events}
              failedNode={selectedRun.failed_node}
              totalTokens={selectedRun.tokens_used}
            />

            <ReviewPanel
              key={selectedRun.run_id}
              status={selectedRun.status}
              revisionRound={selectedRun.revision_round}
              maxRevisionRounds={selectedRun.config.budget.max_revision_rounds}
              diff={selectedRun.current_diff}
              diagnosis={diagnosis}
              verificationOutput={selectedRun.verification_result ?? null}
              onDecision={handleDecision}
              createBranchOption={true}
              isSubmitting={isDeciding}
              exportPatchPath={selectedRun.export_patch_path}
              exportBranchName={selectedRun.export_branch_name}
            />
          </div>
        ) : (
          <div className="flex h-full min-h-64 items-center justify-center rounded-xl border border-dashed border-white/[0.10] bg-[#19191b]/50 p-8 text-center">
            <div className="max-w-md space-y-2">
              <h2 className="text-sm font-medium text-[#ededed]">
                No run selected
              </h2>
              <p className="text-xs leading-relaxed text-[#85858b]">
                Launch a repair run from the sidebar or select an existing run from the queue to inspect its trace and review gate
              </p>
            </div>
          </div>
        )}
      </main>
    </div>
  );
}
