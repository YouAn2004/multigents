import { useEffect, useState, type FormEvent } from "react";
import { ChevronDown, Play, SlidersHorizontal, X } from "lucide-react";
import type { BenchmarkCase, RunBudget, RunConfig } from "../types";

export interface NewRunModalProps {
  isOpen: boolean;
  benchmarks: BenchmarkCase[];
  isSubmitting: boolean;
  errorMessage?: string | null;
  onClose: () => void;
  onCreateRun: (config: RunConfig) => Promise<boolean | void>;
}

const DEFAULT_BUDGET: RunBudget = {
  max_repair_attempts: 3,
  max_schema_retries: 2,
  max_infra_retries: 3,
  max_revision_rounds: 3,
  max_total_tokens: 40000,
  sandbox_timeout_sec: 30,
};

function getBenchmarkId(item: BenchmarkCase, index: number): string {
  return String(item.case_id ?? item.id ?? item.name ?? `case-${index}`);
}

function getBenchmarkLabel(item: BenchmarkCase, index: number): string {
  const id = getBenchmarkId(item, index);
  const title = item.title ?? item.name;
  if (title && String(title) !== id) {
    return `${id}: ${String(title)}`;
  }
  return id;
}

const INPUT_CLASS =
  "w-full rounded-lg border border-white/[0.10] bg-[#141415] px-3 py-2 text-[13px] text-[#ededed] placeholder:text-[#85858b] transition-colors duration-150 hover:border-white/[0.16] focus-visible:border-[#3b82f6] focus-visible:outline-none";

const CODE_INPUT_CLASS = `${INPUT_CLASS} font-code text-xs`;

export function NewRunModal({
  isOpen,
  benchmarks,
  isSubmitting,
  errorMessage,
  onClose,
  onCreateRun,
}: NewRunModalProps) {
  const [selectedBenchmark, setSelectedBenchmark] = useState<string>("");
  const [repoPath, setRepoPath] = useState<string>("");
  const [bugReport, setBugReport] = useState<string>("");
  const [testCommand, setTestCommand] = useState<string>("pytest -q");
  const [allowTestEdits, setAllowTestEdits] = useState<boolean>(false);
  const [budget, setBudget] = useState<RunBudget>(DEFAULT_BUDGET);
  const [showBudgets, setShowBudgets] = useState<boolean>(false);

  useEffect(() => {
    if (!isOpen) {
      return;
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !isSubmitting) {
        onClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [isOpen, isSubmitting, onClose]);

  if (!isOpen) {
    return null;
  }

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
    const result = await onCreateRun({
      repo_path: repoPath.trim(),
      bug_report: bugReport.trim(),
      test_command: testCommand.trim() || "pytest -q",
      allow_test_edits: allowTestEdits,
      sandbox_image: "multigents-sandbox:latest",
      budget,
    });
    if (result !== false) {
      onClose();
    }
  };

  const compactTokenCap = `${Math.round(budget.max_total_tokens / 1000)}k tokens`;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
      onClick={(event) => {
        if (event.target === event.currentTarget && !isSubmitting) {
          onClose();
        }
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="New repair run"
        className="w-full max-w-xl overflow-hidden rounded-2xl border border-white/[0.10] bg-[#19191b] shadow-2xl"
      >
        <div className="flex items-center justify-between border-b border-white/[0.08] px-6 py-4">
          <div>
            <h2 className="text-base font-medium text-[#ededed]">New repair run</h2>
            <p className="mt-0.5 text-xs text-[#85858b]">
              Choose a seeded benchmark repository or point at a local Python Git repository
            </p>
          </div>
          <button
            type="button"
            aria-label="Close modal"
            disabled={isSubmitting}
            onClick={onClose}
            className="flex h-8 w-8 items-center justify-center rounded-lg text-[#85858b] transition-colors duration-150 hover:bg-[#232325] hover:text-[#ededed] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3b82f6]"
          >
            <X className="h-4 w-4" strokeWidth={1.5} />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4 p-6">
          {benchmarks.length > 0 && (
            <div className="space-y-1.5">
              <label htmlFor="benchmark-select" className="block text-xs font-medium text-[#a1a1a6]">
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

          <div className="space-y-1.5">
            <label htmlFor="repo-path" className="block text-xs font-medium text-[#a1a1a6]">
              Repository path
            </label>
            <input
              id="repo-path"
              type="text"
              value={repoPath}
              onChange={(e) => setRepoPath(e.target.value)}
              placeholder="C:\repos\service"
              className={CODE_INPUT_CLASS}
            />
          </div>

          <div className="space-y-1.5">
            <label htmlFor="bug-report" className="block text-xs font-medium text-[#a1a1a6]">
              Bug report or CI log
            </label>
            <textarea
              id="bug-report"
              rows={4}
              value={bugReport}
              onChange={(e) => setBugReport(e.target.value)}
              placeholder="Paste stack trace or failing test description"
              className={INPUT_CLASS}
            />
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div className="space-y-1.5">
              <label htmlFor="test-command" className="block text-xs font-medium text-[#a1a1a6]">
                Test command
              </label>
              <input
                id="test-command"
                type="text"
                value={testCommand}
                onChange={(e) => setTestCommand(e.target.value)}
                className={CODE_INPUT_CLASS}
              />
            </div>

            <div className="flex items-end pb-2">
              <label
                htmlFor="allow-test-edits"
                className="flex cursor-pointer items-center gap-2 text-[13px] text-[#a1a1a6] transition-colors duration-150 hover:text-[#ededed]"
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
              className="flex w-full items-center justify-between px-3 py-2.5 text-xs text-[#a1a1a6] transition-colors duration-150 hover:text-[#ededed] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3b82f6]"
            >
              <span className="flex items-center gap-2">
                <SlidersHorizontal className="h-3.5 w-3.5 text-[#85858b]" strokeWidth={1.5} />
                <span>Budget limits</span>
              </span>
              <span className="flex items-center gap-2 text-xs tabular-nums text-[#85858b]">
                <span>
                  {budget.max_repair_attempts} repairs · {compactTokenCap} · {budget.sandbox_timeout_sec}s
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
                    className={`${INPUT_CLASS} tabular-nums`}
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
                    className={`${INPUT_CLASS} tabular-nums`}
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
                    className={`${INPUT_CLASS} tabular-nums`}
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
                    className={`${INPUT_CLASS} tabular-nums`}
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

          <div className="flex items-center justify-end gap-2 border-t border-white/[0.08] pt-4">
            <button
              type="button"
              disabled={isSubmitting}
              onClick={onClose}
              className="h-9 rounded-lg border border-white/[0.10] bg-transparent px-4 text-[13px] font-medium text-[#a1a1a6] transition-colors duration-150 hover:border-white/[0.16] hover:text-[#ededed] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3b82f6]"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={isSubmitting || !repoPath.trim() || !bugReport.trim()}
              className="flex h-9 items-center gap-2 rounded-lg bg-[#ededed] px-4 text-[13px] font-medium text-[#141415] shadow-[inset_0_1px_0_rgba(255,255,255,0.2)] transition-colors duration-150 hover:bg-white active:scale-[0.98] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3b82f6] disabled:cursor-not-allowed disabled:opacity-40"
            >
              <Play className="h-3.5 w-3.5" strokeWidth={1.5} />
              <span>{isSubmitting ? "Launching..." : "Launch Run"}</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
