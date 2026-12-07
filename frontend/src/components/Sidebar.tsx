import { useState, type FormEvent } from "react";
import { ChevronDown, Play, SlidersHorizontal, Terminal } from "lucide-react";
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

const STATUS_DOT_CLASSES: Record<RunStatus, string> = {
  QUEUED: "bg-[#85858b]",
  RUNNING: "bg-[#3b82f6] animate-live-dot",
  AWAITING_APPROVAL: "bg-[#e5a93c]",
  APPROVED: "bg-[#4cc38a]",
  REJECTED: "bg-[#e5484d]",
  PAUSED_INFRA_ERROR: "bg-[#e5a93c]",
  UNREPRODUCIBLE: "bg-[#85858b]",
  ESCALATED_HUMAN: "bg-[#e5484d]",
};

const STATUS_TEXT_CLASSES: Record<RunStatus, string> = {
  QUEUED: "text-[#a1a1a6]",
  RUNNING: "text-[#93c5fd]",
  AWAITING_APPROVAL: "text-[#e5a93c]",
  APPROVED: "text-[#4cc38a]",
  REJECTED: "text-[#e5484d]",
  PAUSED_INFRA_ERROR: "text-[#e5a93c]",
  UNREPRODUCIBLE: "text-[#a1a1a6]",
  ESCALATED_HUMAN: "text-[#e5484d]",
};

function getBenchmarkId(item: BenchmarkCase, index: number): string {
  return String(item.case_id ?? item.id ?? item.name ?? `case-${index}`);
}

function getBenchmarkLabel(item: BenchmarkCase, index: number): string {
  return String(item.title ?? item.name ?? item.case_id ?? item.id ?? `Benchmark ${index + 1}`);
}

const INPUT_CLASS =
  "w-full rounded-lg border border-white/[0.08] bg-[#141415] px-3 py-2 text-[13px] text-[#ededed] placeholder:text-[#85858b] transition-colors duration-150 hover:border-white/[0.14] focus-visible:border-[#3b82f6] focus-visible:outline-none";

const MONO_INPUT_CLASS = `${INPUT_CLASS} font-mono text-xs`;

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
  const [showBudgets, setShowBudgets] = useState<boolean>(false);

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

  const compactTokenCap = `${Math.round(budget.max_total_tokens / 1000)}k tok`;

  return (
    <aside className="flex h-full w-full flex-col border-b border-white/[0.08] bg-[#0f0f10] lg:w-[304px] lg:shrink-0 lg:border-r lg:border-b-0">
      <div className="border-b border-white/[0.08] p-4">
        <div className="flex items-center gap-2">
          <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded bg-[#232325] text-[#ededed]">
            <Terminal className="h-3.5 w-3.5" strokeWidth={1.5} />
          </span>
          <div className="min-w-0">
            <h1 className="text-[15px] font-medium leading-tight text-[#ededed]">
              MultiGents
            </h1>
            <p className="text-xs text-[#85858b]">Local repair console</p>
          </div>
        </div>

        <section aria-label="System health" className="mt-4 grid grid-cols-3 gap-2">
          {healthEntries.map(({ key, label, data }) => {
            const ok = data?.ok ?? false;
            const dotClass =
              data === undefined
                ? "bg-[#85858b]"
                : ok
                  ? "bg-[#4cc38a]"
                  : "bg-[#e5484d]";
            const statusText =
              data === undefined ? "..." : ok ? "Ready" : "Down";
            const statusClass =
              data === undefined
                ? "text-[#85858b]"
                : ok
                  ? "text-[#a1a1a6]"
                  : "text-[#e5484d]";
            return (
              <div
                key={key}
                title={data?.detail ?? "Checking status"}
                className="flex flex-col gap-1 rounded-lg border border-white/[0.08] bg-[#19191b] px-2 py-2"
              >
                <span className="flex items-center gap-1.5 text-xs font-medium text-[#ededed]">
                  <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${dotClass}`} />
                  <span className="truncate">{label}</span>
                </span>
                <span className={`font-mono text-[11px] tabular-nums ${statusClass}`}>
                  {statusText}
                </span>
              </div>
            );
          })}
        </section>
      </div>

      <form onSubmit={handleSubmit} className="space-y-3 border-b border-white/[0.08] p-4">
        <h2 className="text-[13px] font-medium text-[#ededed]">Run launcher</h2>

        {benchmarks.length > 0 && (
          <div className="space-y-1">
            <label
              htmlFor="benchmark-select"
              className="block text-xs text-[#a1a1a6]"
            >
              Benchmark case
            </label>
            <select
              id="benchmark-select"
              value={selectedBenchmark}
              onChange={(e) => handleBenchmarkChange(e.target.value)}
              className={INPUT_CLASS}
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

        <div className="space-y-1">
          <label
            htmlFor="repo-path"
            className="block text-xs text-[#a1a1a6]"
          >
            Repository path
          </label>
          <input
            id="repo-path"
            type="text"
            value={repoPath}
            onChange={(e) => setRepoPath(e.target.value)}
            placeholder="C:\repos\service"
            className={MONO_INPUT_CLASS}
          />
        </div>

        <div className="space-y-1">
          <label
            htmlFor="bug-report"
            className="block text-xs text-[#a1a1a6]"
          >
            Bug report or CI log
          </label>
          <textarea
            id="bug-report"
            rows={3}
            value={bugReport}
            onChange={(e) => setBugReport(e.target.value)}
            placeholder="Paste stack trace or failing test output"
            className={MONO_INPUT_CLASS}
          />
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div className="space-y-1">
            <label
              htmlFor="test-command"
              className="block text-xs text-[#a1a1a6]"
            >
              Test command
            </label>
            <input
              id="test-command"
              type="text"
              value={testCommand}
              onChange={(e) => setTestCommand(e.target.value)}
              className={MONO_INPUT_CLASS}
            />
          </div>
          <div className="flex items-end pb-2">
            <label
              htmlFor="allow-test-edits"
              className="flex cursor-pointer items-center gap-2 text-xs text-[#a1a1a6] transition-colors duration-150 hover:text-[#ededed]"
            >
              <input
                id="allow-test-edits"
                type="checkbox"
                checked={allowTestEdits}
                onChange={(e) => setAllowTestEdits(e.target.checked)}
                className="h-4 w-4 rounded border-white/[0.16] bg-[#141415] accent-[#3b82f6] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3b82f6]"
              />
              Allow test edits
            </label>
          </div>
        </div>

        <div className="rounded-lg border border-white/[0.08] bg-[#141415]">
          <button
            type="button"
            onClick={() => setShowBudgets((prev) => !prev)}
            aria-expanded={showBudgets}
            className="flex w-full items-center justify-between px-3 py-2 text-xs text-[#a1a1a6] transition-colors duration-150 hover:text-[#ededed] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3b82f6]"
          >
            <span className="flex items-center gap-2">
              <SlidersHorizontal className="h-3.5 w-3.5 text-[#85858b]" strokeWidth={1.5} />
              <span>Budget limits</span>
            </span>
            <span className="flex items-center gap-2 font-mono text-[11px] tabular-nums text-[#85858b]">
              <span>
                {budget.max_repair_attempts}r · {compactTokenCap} · {budget.sandbox_timeout_sec}s
              </span>
              <ChevronDown
                className={`h-3.5 w-3.5 transition-transform duration-150 ${showBudgets ? "rotate-180" : ""}`}
                strokeWidth={1.5}
              />
            </span>
          </button>

          {showBudgets && (
            <div className="grid grid-cols-2 gap-3 border-t border-white/[0.08] p-3">
              <div className="space-y-1">
                <label htmlFor="budget-repairs" className="block text-xs text-[#85858b]">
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
                  className={`${MONO_INPUT_CLASS} tabular-nums`}
                />
              </div>
              <div className="space-y-1">
                <label htmlFor="budget-revisions" className="block text-xs text-[#85858b]">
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
                  className={`${MONO_INPUT_CLASS} tabular-nums`}
                />
              </div>
              <div className="space-y-1">
                <label htmlFor="budget-tokens" className="block text-xs text-[#85858b]">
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
                  className={`${MONO_INPUT_CLASS} tabular-nums`}
                />
              </div>
              <div className="space-y-1">
                <label htmlFor="budget-timeout" className="block text-xs text-[#85858b]">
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
                  className={`${MONO_INPUT_CLASS} tabular-nums`}
                />
              </div>
            </div>
          )}
        </div>

        {errorMessage && (
          <p className="rounded-lg border border-[#e5484d]/30 bg-[#e5484d]/10 px-3 py-2 text-xs text-[#f39a9d]">
            {errorMessage}
          </p>
        )}

        <button
          type="submit"
          disabled={isSubmitting || !repoPath.trim() || !bugReport.trim()}
          className="flex h-9 w-full items-center justify-center gap-2 rounded-lg bg-[#ededed] px-4 text-[13px] font-medium text-[#141415] shadow-[inset_0_1px_0_rgba(255,255,255,0.2)] transition-colors duration-150 hover:bg-white active:scale-[0.98] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3b82f6] disabled:cursor-not-allowed disabled:opacity-40"
        >
          <Play className="h-3.5 w-3.5" strokeWidth={1.5} />
          <span>{isSubmitting ? "Launching..." : "Launch Run"}</span>
        </button>
      </form>

      <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
        <div className="flex items-center justify-between border-b border-white/[0.08] px-4 py-3">
          <h2 className="text-[13px] font-medium text-[#ededed]">Run queue</h2>
          <span className="font-mono text-xs tabular-nums text-[#85858b]">
            {runs.length}
          </span>
        </div>

        <div className="flex-1 space-y-2 overflow-y-auto p-3">
          {runs.length === 0 ? (
            <p className="py-8 text-center text-xs text-[#85858b]">
              No runs yet
            </p>
          ) : (
            runs.map((run) => {
              const selected = run.run_id === selectedRunId;
              return (
                <button
                  key={run.run_id}
                  type="button"
                  onClick={() => onSelectRun(run.run_id)}
                  className={`w-full rounded-lg border p-3 text-left transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3b82f6] ${
                    selected
                      ? "border-white/[0.14] bg-[#232325] shadow-[inset_0_1px_0_rgba(255,255,255,0.08)]"
                      : "border-white/[0.06] bg-[#141415] hover:border-white/[0.12] hover:bg-[#19191b]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex min-w-0 items-center gap-2">
                      <span
                        className={`h-1.5 w-1.5 shrink-0 rounded-full ${STATUS_DOT_CLASSES[run.status]}`}
                      />
                      <span className="truncate font-mono text-xs font-medium text-[#ededed]">
                        {run.run_id}
                      </span>
                    </span>
                    <span
                      className={`shrink-0 font-mono text-[11px] ${STATUS_TEXT_CLASSES[run.status]}`}
                    >
                      {run.status}
                    </span>
                  </div>
                  <p className="mt-2 truncate text-xs text-[#a1a1a6]">
                    {run.config.bug_report}
                  </p>
                  <div className="mt-2 flex items-center justify-between gap-2 font-mono text-[11px] tabular-nums text-[#85858b]">
                    <span className="truncate">{run.config.repo_path}</span>
                    <span className="shrink-0">{run.tokens_used.toLocaleString("en-GB")} tok</span>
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
