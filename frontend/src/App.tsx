import { useCallback, useEffect, useMemo, useState } from "react";
import { Plus } from "lucide-react";
import {
  createRun,
  getHealth,
  getRunDetail,
  listBenchmarks,
  listRuns,
  submitDecision,
  subscribeRunEvents,
} from "./api";
import { NewRunModal } from "./components/NewRunModal";
import { PipelineTimeline } from "./components/PipelineTimeline";
import { ReviewPanel } from "./components/ReviewPanel";
import { Sidebar } from "./components/Sidebar";
import { formatDuration, formatRunStatus, formatShortRepo } from "./format";
import type {
  BenchmarkCase,
  HealthResponse,
  HumanAction,
  RunConfig,
  RunDetailResponse,
  RunRecord,
  RunStatus,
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

const HEADER_STATUS_CLASSES: Record<RunStatus, string> = {
  QUEUED: "border-white/[0.10] bg-[#232325] text-[#a1a1a6]",
  RUNNING: "border-[#3b82f6]/30 bg-[#3b82f6]/10 text-[#93c5fd]",
  AWAITING_APPROVAL: "border-[#e5a93c]/30 bg-[#e5a93c]/10 text-[#e5a93c]",
  APPROVED: "border-[#4cc38a]/30 bg-[#4cc38a]/10 text-[#4cc38a]",
  REJECTED: "border-[#e5484d]/30 bg-[#e5484d]/10 text-[#f39a9d]",
  PAUSED_INFRA_ERROR: "border-[#e5a93c]/30 bg-[#e5a93c]/10 text-[#e5a93c]",
  UNREPRODUCIBLE: "border-white/[0.10] bg-[#232325] text-[#a1a1a6]",
  ESCALATED_HUMAN: "border-[#e5484d]/30 bg-[#e5484d]/10 text-[#f39a9d]",
};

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
  const [isNewRunOpen, setIsNewRunOpen] = useState(false);
  const [pinnedTab, setPinnedTab] = useState<"review" | "trace" | null>(null);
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

  const activeTab: "review" | "trace" =
    pinnedTab ?? (isSelectedRunActive ? "trace" : "review");

  const handleSelectRun = (runId: string) => {
    setSelectedRunId(runId);
    setPinnedTab(null);
  };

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

  const handleCreateRun = async (config: RunConfig): Promise<boolean> => {
    setIsLaunching(true);
    setLaunchError(null);
    try {
      const created = await createRun(config);
      setPinnedTab(null);
      await refreshAll(created.run_id);
      await refreshSelectedRun(created.run_id);
      return true;
    } catch (error) {
      setLaunchError(
        error instanceof Error ? error.message : "Failed to launch pipeline run"
      );
      return false;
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
      setPinnedTab(null);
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
        runs={runs}
        selectedRunId={selectedRunId}
        onSelectRun={handleSelectRun}
        onOpenNewRun={() => {
          setLaunchError(null);
          setIsNewRunOpen(true);
        }}
      />

      <main className="flex-1 overflow-y-auto">
        {selectedRun ? (
          <div className="mx-auto max-w-[1440px] space-y-5 p-6">
            {/* Sticky Run Summary Header */}
            <header className="sticky top-0 z-20 flex flex-wrap items-center justify-between gap-4 rounded-xl border border-white/[0.08] bg-[#19191b]/95 px-5 py-3.5 backdrop-blur-sm">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="truncate text-[15px] font-medium text-[#ededed]">
                    {selectedRun.config.bug_report}
                  </h2>
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-[#85858b]">
                  <span
                    title={selectedRun.config.repo_path}
                    className="rounded-md border border-white/[0.08] bg-[#141415] px-2 py-0.5 text-[#ededed]"
                  >
                    {formatShortRepo(selectedRun.config.repo_path)}
                  </span>
                  <span className="rounded-md border border-white/[0.08] bg-[#141415] px-2 py-0.5 text-[#a1a1a6]">
                    {selectedRun.model}
                  </span>
                  <span className="text-[#85858b]">{selectedRun.run_id}</span>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-4 text-xs tabular-nums">
                <span
                  className={`rounded-md border px-2.5 py-1 text-xs font-medium ${HEADER_STATUS_CLASSES[selectedRun.status]}`}
                >
                  {formatRunStatus(selectedRun.status)}
                </span>
                <span className="text-[#85858b]">
                  Repairs{" "}
                  <span className="font-medium text-[#ededed]">
                    {selectedRun.repair_attempt}/{selectedRun.config.budget.max_repair_attempts}
                  </span>
                </span>
                <span className="h-3 w-px bg-white/[0.08]" aria-hidden="true" />
                <span className="text-[#85858b]">
                  Tokens{" "}
                  <span className="font-medium text-[#ededed]">
                    {selectedRun.tokens_used.toLocaleString("en-GB")}
                  </span>
                </span>
                <span className="h-3 w-px bg-white/[0.08]" aria-hidden="true" />
                <span className="text-[#85858b]">
                  {formatDuration(selectedRun.duration_ms)}
                </span>
              </div>
            </header>

            {actionError && (
              <div className="rounded-lg border border-[#e5484d]/30 bg-[#e5484d]/10 px-4 py-3 text-xs text-[#f39a9d]">
                {actionError}
              </div>
            )}

            {/* Always-visible 5-Step Connected Pipeline Stepper */}
            <PipelineTimeline
              section="stepper"
              status={selectedRun.status}
              events={events}
              failedNode={selectedRun.failed_node}
              totalTokens={selectedRun.tokens_used}
            />

            {/* Workbench Mode Tabs */}
            <div
              role="tablist"
              aria-label="Run workspace views"
              className="flex items-center gap-1 border-b border-white/[0.08]"
            >
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === "review"}
                onClick={() => setPinnedTab("review")}
                className={`border-b-2 px-4 py-2.5 text-[13px] font-medium transition-colors duration-150 ${
                  activeTab === "review"
                    ? "border-[#ededed] text-[#ededed]"
                    : "border-transparent text-[#85858b] hover:text-[#ededed]"
                }`}
              >
                Review &amp; Diff
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === "trace"}
                onClick={() => setPinnedTab("trace")}
                className={`flex items-center gap-2 border-b-2 px-4 py-2.5 text-[13px] font-medium transition-colors duration-150 ${
                  activeTab === "trace"
                    ? "border-[#ededed] text-[#ededed]"
                    : "border-transparent text-[#85858b] hover:text-[#ededed]"
                }`}
              >
                <span>Live Trace</span>
                <span className="rounded bg-[#232325] px-1.5 py-0.5 text-[11px] tabular-nums text-[#a1a1a6]">
                  {events.length}
                </span>
              </button>
            </div>

            {activeTab === "review" ? (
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
            ) : (
              <PipelineTimeline
                section="events"
                status={selectedRun.status}
                events={events}
                failedNode={selectedRun.failed_node}
                totalTokens={selectedRun.tokens_used}
              />
            )}
          </div>
        ) : (
          <div className="flex h-full min-h-[420px] items-center justify-center p-6">
            <div className="max-w-md rounded-2xl border border-white/[0.08] bg-[#19191b] p-8 text-center">
              <h2 className="text-base font-medium text-[#ededed]">
                Ready to triage a repository
              </h2>
              <p className="mt-2 text-[13px] leading-relaxed text-[#85858b]">
                Launch a repair run on a built-in benchmark case or any local Python Git repository to watch the pipeline verify a patch in Docker
              </p>
              <button
                type="button"
                onClick={() => {
                  setLaunchError(null);
                  setIsNewRunOpen(true);
                }}
                className="mt-5 inline-flex h-9 items-center gap-2 rounded-lg bg-[#ededed] px-4 text-[13px] font-medium text-[#141415] transition-colors duration-150 hover:bg-white active:scale-[0.98]"
              >
                <Plus className="h-4 w-4" strokeWidth={1.75} />
                <span>New run</span>
              </button>
            </div>
          </div>
        )}
      </main>

      <NewRunModal
        isOpen={isNewRunOpen}
        benchmarks={benchmarks}
        isSubmitting={isLaunching}
        errorMessage={launchError}
        onClose={() => setIsNewRunOpen(false)}
        onCreateRun={handleCreateRun}
      />
    </div>
  );
}
