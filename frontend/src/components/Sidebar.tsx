import { Plus, Terminal } from "lucide-react";
import { formatDuration, formatRunStatus, formatShortRepo } from "../format";
import type { HealthResponse, RunRecord, RunStatus } from "../types";

export interface SidebarProps {
  health: HealthResponse | null;
  runs: RunRecord[];
  selectedRunId: string | null;
  onSelectRun: (runId: string) => void;
  onOpenNewRun: () => void;
}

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
  REJECTED: "text-[#f39a9d]",
  PAUSED_INFRA_ERROR: "text-[#e5a93c]",
  UNREPRODUCIBLE: "text-[#a1a1a6]",
  ESCALATED_HUMAN: "text-[#f39a9d]",
};

export function Sidebar({
  health,
  runs,
  selectedRunId,
  onSelectRun,
  onOpenNewRun,
}: SidebarProps) {
  const healthEntries = [
    { key: "ollama", label: "Ollama", data: health?.ollama },
    { key: "docker", label: "Docker", data: health?.docker },
    { key: "postgres", label: "Postgres", data: health?.postgres },
  ];

  return (
    <aside className="flex h-full w-full flex-col border-b border-white/[0.08] bg-[#0f0f10] lg:w-[272px] lg:shrink-0 lg:border-r lg:border-b-0">
      <div className="space-y-4 border-b border-white/[0.08] p-4">
        <div className="flex items-center gap-2.5">
          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-[#232325] text-[#ededed]">
            <Terminal className="h-4 w-4" strokeWidth={1.5} />
          </span>
          <div className="min-w-0">
            <h1 className="text-[15px] font-medium leading-tight text-[#ededed]">
              MultiGents
            </h1>
            <p className="text-xs text-[#85858b]">Autonomous repair</p>
          </div>
        </div>

        <button
          type="button"
          onClick={onOpenNewRun}
          className="flex h-9 w-full items-center justify-center gap-2 rounded-lg bg-[#ededed] px-4 text-[13px] font-medium text-[#141415] shadow-[inset_0_1px_0_rgba(255,255,255,0.2)] transition-colors duration-150 hover:bg-white active:scale-[0.98] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3b82f6]"
        >
          <Plus className="h-4 w-4" strokeWidth={1.75} />
          <span>New run</span>
        </button>
      </div>

      <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
        <div className="flex items-center justify-between px-4 py-3">
          <h2 className="text-xs font-medium text-[#a1a1a6]">Runs</h2>
          <span className="text-xs tabular-nums text-[#85858b]">{runs.length}</span>
        </div>

        <div className="flex-1 space-y-1.5 overflow-y-auto px-3 pb-3">
          {runs.length === 0 ? (
            <div className="rounded-lg border border-dashed border-white/[0.08] px-3 py-8 text-center text-xs text-[#85858b]">
              No runs yet
            </div>
          ) : (
            runs.map((run) => {
              const selected = run.run_id === selectedRunId;
              const shortRepo = formatShortRepo(run.config.repo_path);
              return (
                <button
                  key={run.run_id}
                  type="button"
                  onClick={() => onSelectRun(run.run_id)}
                  className={`w-full rounded-lg border p-3 text-left transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3b82f6] ${
                    selected
                      ? "border-white/[0.14] bg-[#232325] shadow-[inset_0_1px_0_rgba(255,255,255,0.08)]"
                      : "border-transparent bg-transparent hover:border-white/[0.08] hover:bg-[#19191b]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex min-w-0 items-center gap-2">
                      <span
                        className={`h-1.5 w-1.5 shrink-0 rounded-full ${STATUS_DOT_CLASSES[run.status]}`}
                      />
                      <span className="truncate text-[13px] font-medium text-[#ededed]">
                        {shortRepo}
                      </span>
                    </span>
                    <span className={`shrink-0 text-[11px] font-medium ${STATUS_TEXT_CLASSES[run.status]}`}>
                      {formatRunStatus(run.status)}
                    </span>
                  </div>

                  <p className="mt-1.5 truncate text-xs text-[#a1a1a6]">
                    {run.config.bug_report}
                  </p>

                  <div className="mt-2 flex items-center justify-between text-[11px] tabular-nums text-[#85858b]">
                    <span>{formatDuration(run.duration_ms)}</span>
                    <span>{run.tokens_used.toLocaleString("en-GB")} tokens</span>
                  </div>
                </button>
              );
            })
          )}
        </div>
      </div>

      <section
        aria-label="System health"
        className="flex items-center justify-between gap-2 border-t border-white/[0.08] px-4 py-3"
      >
        {healthEntries.map(({ key, label, data }) => {
          const ok = data?.ok ?? false;
          const dotClass =
            data === undefined
              ? "bg-[#85858b]"
              : ok
                ? "bg-[#4cc38a]"
                : "bg-[#e5484d]";
          return (
            <div
              key={key}
              title={data?.detail ?? "Checking status"}
              className="flex items-center gap-1.5 text-xs text-[#a1a1a6]"
            >
              <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${dotClass}`} />
              <span>{label}</span>
            </div>
          );
        })}
      </section>
    </aside>
  );
}
