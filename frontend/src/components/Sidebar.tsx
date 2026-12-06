import { useState, type FormEvent } from "react";
import type {
  BenchmarkCase,
  HealthResponse,
  RunBudget,
  RunConfig,
  RunRecord,
  RunStatus,
} from "../types";

export interface SidebarProps {
  health: HealthResponse | null;
  benchmarks: BenchmarkCase[];
  runs: RunRecord[];
  selectedRunId: string | null;
  onSelectRun: (runId: string) => void;
  onCreateRun: (config: RunConfig) => Promise<void>;
  isSubmitting: boolean;
  errorMessage?: string | null;
}

const DEFAULT_BUDGET: RunBudget = {
  max_repair_attempts: 3,
  max_schema_retries: 2,
  max_infra_retries: 3,
  max_revision_rounds: 3,
  max_total_tokens: 40000,
  sandbox_timeout_sec: 30,
};

const STATUS_PILL_CLASSES: Record<RunStatus, string> = {
  QUEUED: "border-slate-700 bg-slate-800 text-slate-300",
  RUNNING: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  AWAITING_APPROVAL: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  APPROVED: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  REJECTED: "border-rose-500/40 bg-rose-500/15 text-rose-300",
  PAUSED_INFRA_ERROR: "border-purple-500/40 bg-purple-500/15 text-purple-300",
  UNREPRODUCIBLE: "border-zinc-500/40 bg-zinc-500/15 text-zinc-300",
  ESCALATED_HUMAN: "border-orange-500/40 bg-orange-500/15 text-orange-300",
};

function getBenchmarkId(item: BenchmarkCase, index: number): string {
  return String(item.case_id ?? item.id ?? item.name ?? `case-${index}`);
}

function getBenchmarkLabel(item: BenchmarkCase, index: number): string {
  return String(item.title ?? item.name ?? item.case_id ?? item.id ?? `Benchmark ${index + 1}`);
}

export function Sidebar({
  health,
  benchmarks,
  runs,
  selectedRunId,
  onSelectRun,
  onCreateRun,
  isSubmitting,
  errorMessage,
}: SidebarProps) {
  const [selectedBenchmark, setSelectedBenchmark] = useState<string>("");
  const [repoPath, setRepoPath] = useState<string>("");
  const [bugReport, setBugReport] = useState<string>("");
  const [testCommand, setTestCommand] = useState<string>("pytest -q");
  const [allowTestEdits, setAllowTestEdits] = useState<boolean>(false);
  const [budget, setBudget] = useState<RunBudget>(DEFAULT_BUDGET);

  const handleBenchmarkChange = (value: string) => {
    setSelectedBenchmark(value);
    if (!value) {
      return;
    }
    const found = benchmarks.find((item, idx) => getBenchmarkId(item, idx) === value);
    if (!found) {
      return;
    }
    const resolvedRepoPath =
      typeof found.repo_path === "string" && found.repo_path.trim()
        ? found.repo_path
        : `benchmark:${found.case_id ?? value}`;
    setRepoPath(resolvedRepoPath);
    if (typeof found.bug_report === "string") {
      setBugReport(found.bug_report);
    }
    if (typeof found.test_command === "string") {
      setTestCommand(found.test_command);
    }
    if (typeof found.allow_test_edits === "boolean") {
      setAllowTestEdits(found.allow_test_edits);
    }
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!repoPath.trim() || !bugReport.trim()) {
      return;
    }
    await onCreateRun({
      repo_path: repoPath.trim(),
      bug_report: bugReport.trim(),
      test_command: testCommand.trim() || "pytest -q",
      allow_test_edits: allowTestEdits,
      sandbox_image: "multigents-sandbox:latest",
      budget,
    });
  };

  const healthEntries = [
    { key: "ollama", label: "Ollama", data: health?.ollama },
    { key: "docker", label: "Docker", data: health?.docker },
    { key: "postgres", label: "Postgres", data: health?.postgres },
  ];

  return (
    <aside className="flex h-full w-full flex-col border-r border-slate-800 bg-slate-900/70 lg:w-96 lg:shrink-0">
      <div className="border-b border-slate-800 px-4 py-3">
        <div className="flex items-center justify-between">
          <div>
            <h1 className="text-sm font-semibold tracking-wide text-slate-100">
              MultiGents
            </h1>
            <p className="text-xs text-slate-400">
              Local Autonomous Repair Console
            </p>
          </div>
          <span className="rounded border border-slate-700 bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-300">
            HITL v1
          </span>
        </div>

        <section aria-label="System health" className="mt-3 grid grid-cols-3 gap-1.5">
          {healthEntries.map(({ key, label, data }) => {
            const ok = data?.ok ?? false;
            const tone =
              data === undefined
                ? "border-slate-700 bg-slate-800/80 text-slate-400"
                : ok
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                  : "border-rose-500/40 bg-rose-500/15 text-rose-300";
            const dot =
              data === undefined
                ? "bg-slate-500"
                : ok
                  ? "bg-emerald-400"
                  : "bg-rose-400";
            return (
              <div
                key={key}
                title={data?.detail ?? "Checking status..."}
                className={`flex items-center justify-between rounded border px-2 py-1 text-xs ${tone}`}
              >
                <span className="flex items-center gap-1.5 font-medium">
                  <span className={`h-1.5 w-1.5 rounded-full ${dot}`} />
                  {label}
                </span>
                <span className="font-mono text-[10px] uppercase">
                  {data === undefined ? "..." : ok ? "OK" : "ERR"}
                </span>
              </div>
            );
          })}
        </section>
      </div>

      <form onSubmit={handleSubmit} className="space-y-3 border-b border-slate-800 p-4">
        <div className="flex items-center justify-between">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Run Launcher
          </h2>
        </div>

        {benchmarks.length > 0 && (
          <div>
            <label
              htmlFor="benchmark-select"
              className="mb-1 block text-xs font-medium text-slate-300"
            >
              Benchmark case
            </label>
            <select
              id="benchmark-select"
              value={selectedBenchmark}
              onChange={(e) => handleBenchmarkChange(e.target.value)}
              className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
            >
              <option value="">Custom local repository</option>
              {benchmarks.map((item, idx) => {
                const id = getBenchmarkId(item, idx);
                return (
                  <option key={id} value={id}>
                    {getBenchmarkLabel(item, idx)}
                  </option>
                );
              })}
            </select>
          </div>
        )}

        <div>
          <label
            htmlFor="repo-path"
            className="mb-1 block text-xs font-medium text-slate-300"
          >
            Repository path
          </label>
          <input
            id="repo-path"
            type="text"
            value={repoPath}
            onChange={(e) => setRepoPath(e.target.value)}
            placeholder="C:\repos\target-service"
            className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-600 focus:border-sky-500 focus:outline-none"
          />
        </div>

        <div>
          <label
            htmlFor="bug-report"
            className="mb-1 block text-xs font-medium text-slate-300"
          >
            Bug report / CI log
          </label>
          <textarea
            id="bug-report"
            rows={3}
            value={bugReport}
            onChange={(e) => setBugReport(e.target.value)}
            placeholder="Paste failing stack trace or bug description..."
            className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-600 focus:border-sky-500 focus:outline-none"
          />
        </div>

        <div className="grid grid-cols-2 gap-2">
          <div>
            <label
              htmlFor="test-command"
              className="mb-1 block text-xs font-medium text-slate-300"
            >
              Test command
            </label>
            <input
              id="test-command"
              type="text"
              value={testCommand}
              onChange={(e) => setTestCommand(e.target.value)}
              className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
            />
          </div>
          <div className="flex items-end pb-1">
            <label
              htmlFor="allow-test-edits"
              className="flex cursor-pointer items-center gap-2 text-xs text-slate-300"
            >
              <input
                id="allow-test-edits"
                type="checkbox"
                checked={allowTestEdits}
                onChange={(e) => setAllowTestEdits(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-950 text-sky-500 focus:ring-sky-500"
              />
              Allow test edits
            </label>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-2">
          <div>
            <label
              htmlFor="budget-repairs"
              className="mb-1 block text-[11px] text-slate-400"
            >
              Max repair attempts
            </label>
            <input
              id="budget-repairs"
              type="number"
              min={1}
              max={10}
              value={budget.max_repair_attempts}
              onChange={(e) =>
                setBudget((prev) => ({
                  ...prev,
                  max_repair_attempts: Number(e.target.value) || 1,
                }))
              }
              className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
            />
          </div>
          <div>
            <label
              htmlFor="budget-revisions"
              className="mb-1 block text-[11px] text-slate-400"
            >
              Max revision rounds
            </label>
            <input
              id="budget-revisions"
              type="number"
              min={1}
              max={10}
              value={budget.max_revision_rounds}
              onChange={(e) =>
                setBudget((prev) => ({
                  ...prev,
                  max_revision_rounds: Number(e.target.value) || 1,
                }))
              }
              className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
            />
          </div>
          <div>
            <label
              htmlFor="budget-tokens"
              className="mb-1 block text-[11px] text-slate-400"
            >
              Max tokens
            </label>
            <input
              id="budget-tokens"
              type="number"
              min={1000}
              step={1000}
              value={budget.max_total_tokens}
              onChange={(e) =>
                setBudget((prev) => ({
                  ...prev,
                  max_total_tokens: Number(e.target.value) || 1000,
                }))
              }
              className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
            />
          </div>
          <div>
            <label
              htmlFor="budget-timeout"
              className="mb-1 block text-[11px] text-slate-400"
            >
              Sandbox timeout (s)
            </label>
            <input
              id="budget-timeout"
              type="number"
              min={5}
              max={300}
              value={budget.sandbox_timeout_sec}
              onChange={(e) =>
                setBudget((prev) => ({
                  ...prev,
                  sandbox_timeout_sec: Number(e.target.value) || 30,
                }))
              }
              className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
            />
          </div>
        </div>

        {errorMessage && (
          <p className="rounded border border-rose-500/40 bg-rose-500/10 px-2.5 py-1.5 text-xs text-rose-300">
            {errorMessage}
          </p>
        )}

        <button
          type="submit"
          disabled={isSubmitting || !repoPath.trim() || !bugReport.trim()}
          className="w-full rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-sky-500 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {isSubmitting ? "Launching..." : "Launch Run"}
        </button>
      </form>

      <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
        <div className="flex items-center justify-between border-b border-slate-800 px-4 py-2">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Run Queue
          </h2>
          <span className="font-mono text-[11px] text-slate-400">
            {runs.length}
          </span>
        </div>

        <div className="flex-1 space-y-1.5 overflow-y-auto p-3">
          {runs.length === 0 ? (
            <p className="py-6 text-center text-xs text-slate-500">
              No pipeline runs recorded yet.
            </p>
          ) : (
            runs.map((run) => {
              const selected = run.run_id === selectedRunId;
              return (
                <button
                  key={run.run_id}
                  type="button"
                  onClick={() => onSelectRun(run.run_id)}
                  className={`w-full rounded border p-2.5 text-left transition ${
                    selected
                      ? "border-sky-500/60 bg-slate-800/90"
                      : "border-slate-800 bg-slate-950/60 hover:border-slate-700 hover:bg-slate-800/50"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-mono text-xs font-medium text-slate-200">
                      {run.run_id}
                    </span>
                    <span
                      className={`shrink-0 rounded border px-1.5 py-0.5 font-mono text-[10px] font-medium ${STATUS_PILL_CLASSES[run.status]}`}
                    >
                      {run.status}
                    </span>
                  </div>
                  <p className="mt-1 truncate text-xs text-slate-400">
                    {run.config.bug_report}
                  </p>
                  <div className="mt-1.5 flex items-center justify-between font-mono text-[10px] text-slate-500">
                    <span className="truncate">{run.config.repo_path}</span>
                    <span className="shrink-0">{run.tokens_used} tok</span>
                  </div>
                </button>
              );
            })
          )}
        </div>
      </div>
    </aside>
  );
}
