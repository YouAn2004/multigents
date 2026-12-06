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
        error instanceof Error ? error.message : "Failed to load run details."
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
          error instanceof Error ? error.message : "Failed to load run details."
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
    const hasActiveRun = runs.some(
      (r) => r.status === "QUEUED" || r.status === "RUNNING"
    );
    if (!hasActiveRun) {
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
  }, [runs, selectedRunId, isSelectedRunActive, refreshSelectedRun]);

  const handleCreateRun = async (config: RunConfig) => {
    setIsLaunching(true);
    setLaunchError(null);
    try {
      const created = await createRun(config);
      await refreshAll(created.run_id);
      await refreshSelectedRun(created.run_id);
    } catch (error) {
      setLaunchError(
        error instanceof Error ? error.message : "Failed to launch pipeline run."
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
        error instanceof Error ? error.message : "Failed to submit human decision."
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
    <div className="flex min-h-screen flex-col bg-slate-950 text-slate-100 lg:h-screen lg:flex-row lg:overflow-hidden">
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

      <main className="flex-1 overflow-y-auto p-4 lg:p-6">
        {selectedRun ? (
          <div className="mx-auto max-w-5xl space-y-4">
            <header className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 bg-slate-900/70 px-4 py-3">
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className="font-mono text-sm font-semibold text-slate-100">
                    {selectedRun.run_id}
                  </span>
                  <span className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 font-mono text-[11px] text-slate-300">
                    {selectedRun.model}
                  </span>
                </div>
                <p className="mt-0.5 truncate font-mono text-xs text-slate-400">
                  {selectedRun.config.repo_path}
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-3 font-mono text-xs text-slate-300">
                <span>
                  Repairs: {selectedRun.repair_attempt}/
                  {selectedRun.config.budget.max_repair_attempts}
                </span>
                <span>
                  Revisions: {selectedRun.revision_round}/
                  {selectedRun.config.budget.max_revision_rounds}
                </span>
                <span>Duration: {selectedRun.duration_ms} ms</span>
              </div>
            </header>

            {actionError && (
              <div className="rounded border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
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
          <div className="flex h-full min-h-64 items-center justify-center rounded-lg border border-dashed border-slate-800 bg-slate-900/30 p-8 text-center">
            <div className="max-w-md space-y-2">
              <h2 className="text-sm font-semibold text-slate-200">
                No run selected
              </h2>
              <p className="text-xs text-slate-400">
                Launch a repair run from the left sidebar or select an existing run from the queue to inspect its live SSE trace and review gate.
              </p>
            </div>
          </div>
        )}
      </main>
    </div>
  );
}
