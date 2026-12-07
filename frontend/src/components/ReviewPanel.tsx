import { useState } from "react";
import { Check, Copy, FileDiff, GitBranch, RotateCcw, ShieldAlert, X } from "lucide-react";
import { formatDuration, formatRunStatus, parseDiffMeta } from "../format";
import type { HumanAction, RunStatus, VerificationResult } from "../types";

export interface ReviewPanelProps {
  status: RunStatus;
  revisionRound: number;
  maxRevisionRounds: number;
  diff: string;
  diagnosis: string | null;
  verificationOutput: VerificationResult | string | null;
  onDecision: (action: HumanAction) => void | boolean | Promise<void | boolean>;
  createBranchOption?: boolean;
  isSubmitting?: boolean;
  exportPatchPath?: string | null;
  exportBranchName?: string | null;
}

type DiffLineKind = "meta" | "hunk" | "add" | "remove" | "context";

function getDiffLineKind(line: string): DiffLineKind {
  if (line.startsWith("+++") || line.startsWith("---")) {
    return "meta";
  }
  if (line.startsWith("@@")) {
    return "hunk";
  }
  if (line.startsWith("+")) {
    return "add";
  }
  if (line.startsWith("-")) {
    return "remove";
  }
  return "context";
}

function getDiffLineClass(line: string): string {
  const kind = getDiffLineKind(line);
  if (kind === "meta") {
    return "bg-[#19191b] text-[#a1a1a6] font-medium";
  }
  if (kind === "hunk") {
    return "bg-[#3b82f6]/10 text-[#93c5fd]";
  }
  if (kind === "add") {
    return "bg-[#4cc38a]/10 text-[#8ce3b5]";
  }
  if (kind === "remove") {
    return "bg-[#e5484d]/10 text-[#f39a9d]";
  }
  return "text-[#a1a1a6]";
}

export function ReviewPanel({
  status,
  revisionRound,
  maxRevisionRounds,
  diff,
  diagnosis,
  verificationOutput,
  onDecision,
  createBranchOption = true,
  isSubmitting = false,
  exportPatchPath,
  exportBranchName,
}: ReviewPanelProps) {
  const [feedback, setFeedback] = useState("");
  const [createBranch, setCreateBranch] = useState(false);
  const [copied, setCopied] = useState(false);
  const [activeLogTab, setActiveLogTab] = useState<"pytest" | "ruff">("pytest");

  const isAwaitingApproval = status === "AWAITING_APPROVAL";
  const isEscalatedHuman = status === "ESCALATED_HUMAN";
  const isPausedInfra = status === "PAUSED_INFRA_ERROR";
  const isInteractiveGate = isAwaitingApproval || isEscalatedHuman || isPausedInfra;
  const canRevise = revisionRound < maxRevisionRounds;

  const trimmedFeedback = feedback.trim();
  const diffLines = diff ? diff.split(/\r?\n/) : [];
  const diffMeta = parseDiffMeta(diff);

  const handleCopyDiff = async () => {
    if (!diff || !navigator.clipboard?.writeText) {
      return;
    }
    try {
      await navigator.clipboard.writeText(diff);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard may be unavailable in restricted contexts.
    }
  };

  const handleAction = async (action: HumanAction["action"]) => {
    if (action === "APPROVE") {
      await onDecision({
        action: "APPROVE",
        create_branch: createBranchOption ? createBranch : false,
      });
      return;
    }

    if (action === "RETRY_FROM_CHECKPOINT") {
      await onDecision({
        action: "RETRY_FROM_CHECKPOINT",
      });
      return;
    }

    try {
      const result = await onDecision({
        action,
        ...(trimmedFeedback ? { feedback: trimmedFeedback } : {}),
      });
      if (action === "REVISE" && result !== false) {
        setFeedback("");
      }
    } catch {
      // Errors are surfaced by the parent caller; preserve draft feedback on failure.
    }
  };

  return (
    <div className="space-y-5">
      {/* Top Human Gate Decision Bar: immediately accessible above the fold */}
      <section className="rounded-xl border border-white/[0.08] bg-[#19191b] px-5 py-4">
        {isInteractiveGate ? (
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex items-center gap-3">
              <ShieldAlert className="h-4 w-4 shrink-0 text-[#a1a1a6]" strokeWidth={1.5} />
              <div>
                <div className="flex items-center gap-2">
                  <h2 className="text-sm font-medium text-[#ededed]">
                    {formatRunStatus(status)}
                  </h2>
                  <span className="text-xs tabular-nums text-[#85858b]">
                    Revision {revisionRound} of {maxRevisionRounds}
                  </span>
                </div>
                {!canRevise && (isAwaitingApproval || isEscalatedHuman) && (
                  <p className="mt-0.5 text-xs tabular-nums text-[#e5a93c]">
                    Revision limit reached ({revisionRound}/{maxRevisionRounds}). Only{" "}
                    {isAwaitingApproval ? "Approve or Reject" : "Reject"} remains available
                  </p>
                )}
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              {isAwaitingApproval && createBranchOption && (
                <label className="flex cursor-pointer items-center gap-2 text-xs text-[#a1a1a6] transition-colors duration-150 hover:text-[#ededed]">
                  <input
                    type="checkbox"
                    checked={createBranch}
                    onChange={(e) => setCreateBranch(e.target.checked)}
                    className="h-4 w-4 rounded border-white/[0.16] bg-[#141415] accent-[#4cc38a] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3b82f6]"
                  />
                  <GitBranch className="h-3.5 w-3.5 text-[#85858b]" strokeWidth={1.5} />
                  <span>Create local branch</span>
                </label>
              )}

              <div className="flex flex-wrap items-center gap-2">
                {isAwaitingApproval && (
                  <button
                    type="button"
                    disabled={isSubmitting}
                    onClick={() => void handleAction("APPROVE")}
                    className="flex h-9 items-center gap-2 rounded-lg bg-[#4cc38a] px-4 text-[13px] font-medium text-[#0b1a12] transition-colors duration-150 hover:bg-[#5cd099] active:scale-[0.98] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#4cc38a] disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    <Check className="h-4 w-4" strokeWidth={1.75} />
                    <span>Approve &amp; Export Patch</span>
                  </button>
                )}

                {isPausedInfra && (
                  <button
                    type="button"
                    disabled={isSubmitting}
                    onClick={() => void handleAction("RETRY_FROM_CHECKPOINT")}
                    className="flex h-9 items-center gap-2 rounded-lg bg-[#ededed] px-4 text-[13px] font-medium text-[#141415] transition-colors duration-150 hover:bg-white active:scale-[0.98] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3b82f6] disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    <RotateCcw className="h-3.5 w-3.5" strokeWidth={1.5} />
                    <span>Resume from Checkpoint</span>
                  </button>
                )}

                {(isAwaitingApproval || isEscalatedHuman) && (
                  <button
                    type="button"
                    disabled={!canRevise || isSubmitting}
                    onClick={() => void handleAction("REVISE")}
                    title={
                      canRevise
                        ? "Return patch to coder with feedback"
                        : "Maximum revision rounds reached"
                    }
                    className="flex h-9 items-center gap-2 rounded-lg border border-white/[0.10] bg-[#232325] px-4 text-[13px] font-medium text-[#ededed] transition-colors duration-150 hover:border-white/[0.18] hover:bg-[#2b2b2e] active:scale-[0.98] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3b82f6] disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    <RotateCcw className="h-3.5 w-3.5 text-[#a1a1a6]" strokeWidth={1.5} />
                    <span>Request Revision</span>
                  </button>
                )}

                <button
                  type="button"
                  disabled={isSubmitting}
                  onClick={() => void handleAction("REJECT")}
                  className="flex h-9 items-center gap-2 rounded-lg border border-white/[0.08] bg-transparent px-3.5 text-[13px] font-medium text-[#a1a1a6] transition-colors duration-150 hover:border-[#e5484d]/40 hover:bg-[#e5484d]/10 hover:text-[#f39a9d] active:scale-[0.98] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#e5484d] disabled:cursor-not-allowed disabled:opacity-40"
                >
                  <X className="h-4 w-4" strokeWidth={1.5} />
                  <span>Reject</span>
                </button>
              </div>
            </div>
          </div>
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-2 text-[13px]">
            {status === "APPROVED" && (
              <div className="space-y-1">
                <p className="font-medium text-[#4cc38a]">Patch approved and exported</p>
                <div className="flex flex-wrap gap-4 text-xs text-[#a1a1a6]">
                  {exportPatchPath && (
                    <span className="font-code">Patch: {exportPatchPath}</span>
                  )}
                  {exportBranchName && (
                    <span className="font-code">Branch: {exportBranchName}</span>
                  )}
                </div>
              </div>
            )}
            {status === "REJECTED" && (
              <p className="font-medium text-[#f39a9d]">Rejected by operator</p>
            )}
            {status === "UNREPRODUCIBLE" && (
              <p className="text-[#a1a1a6]">
                Baseline tests already passed in the sandbox, so no patch was generated
              </p>
            )}
            {(status === "QUEUED" || status === "RUNNING") && (
              <p className="text-[#a1a1a6]">
                Pipeline active. Review controls unlock once verification finishes or escalates
              </p>
            )}
            <span className="text-xs tabular-nums text-[#85858b]">
              Revision {revisionRound} of {maxRevisionRounds}
            </span>
          </div>
        )}
      </section>

      {/* 60/40 Split Workbench: Proposed Diff on left, Diagnosis + Verification + Feedback on right */}
      <div className="grid grid-cols-1 gap-5 xl:grid-cols-12">
        <section className="flex flex-col overflow-hidden rounded-xl border border-white/[0.08] bg-[#19191b] xl:col-span-7">
          <div className="flex items-center justify-between gap-3 border-b border-white/[0.08] px-4 py-3">
            <div className="flex min-w-0 items-center gap-2">
              <FileDiff className="h-4 w-4 shrink-0 text-[#85858b]" strokeWidth={1.5} />
              <h3 className="truncate text-[13px] font-medium text-[#ededed]">
                {diffMeta.fileName ?? "Proposed diff"}
              </h3>
              {diffLines.length > 0 && (
                <span className="flex items-center gap-1.5 text-xs tabular-nums">
                  <span className="text-[#4cc38a]">+{diffMeta.added}</span>
                  <span className="text-[#f39a9d]">-{diffMeta.removed}</span>
                </span>
              )}
            </div>

            {diffLines.length > 0 && (
              <button
                type="button"
                onClick={() => void handleCopyDiff()}
                className="flex items-center gap-1.5 rounded-md border border-white/[0.08] bg-[#141415] px-2.5 py-1 text-xs text-[#a1a1a6] transition-colors duration-150 hover:border-white/[0.16] hover:text-[#ededed]"
              >
                <Copy className="h-3.5 w-3.5" strokeWidth={1.5} />
                <span>{copied ? "Copied" : "Copy diff"}</span>
              </button>
            )}
          </div>

          {diffLines.length === 0 ? (
            <div className="flex min-h-[260px] flex-1 items-center justify-center bg-[#0f0f10] p-6 text-xs text-[#85858b]">
              No unified diff available
            </div>
          ) : (
            <div className="font-code max-h-[540px] flex-1 overflow-auto bg-[#0f0f10] text-xs">
              {diffLines.map((line, index) => (
                <div
                  key={`${index}-${line.slice(0, 16)}`}
                  className={`flex ${getDiffLineClass(line)}`}
                >
                  <span className="w-10 shrink-0 select-none border-r border-white/[0.06] px-2 py-0.5 text-right tabular-nums text-[#85858b]">
                    {index + 1}
                  </span>
                  <span
                    data-diff-kind={getDiffLineKind(line)}
                    className="flex-1 px-3 py-0.5 whitespace-pre"
                  >
                    {line || " "}
                  </span>
                </div>
              ))}
            </div>
          )}
        </section>

        <div className="space-y-5 xl:col-span-5">
          <section className="rounded-xl border border-white/[0.08] bg-[#19191b] p-4">
            <h3 className="text-[13px] font-medium text-[#ededed]">Root-cause diagnosis</h3>
            <div className="mt-2.5 rounded-lg border border-white/[0.06] bg-[#141415] p-3 text-[13px] leading-relaxed text-[#a1a1a6] whitespace-pre-wrap">
              {diagnosis || "Diagnosis pending"}
            </div>
          </section>

          <section className="overflow-hidden rounded-xl border border-white/[0.08] bg-[#19191b]">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.08] px-4 py-3">
              <div className="flex items-center gap-2">
                <h3 className="text-[13px] font-medium text-[#ededed]">Verification</h3>
                {verificationOutput && typeof verificationOutput !== "string" && (
                  <span
                    className={`flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-[11px] font-medium ${
                      verificationOutput.passed
                        ? "border-[#4cc38a]/25 bg-[#4cc38a]/10 text-[#4cc38a]"
                        : "border-[#e5484d]/30 bg-[#e5484d]/10 text-[#f39a9d]"
                    }`}
                  >
                    <span
                      className={`h-1.5 w-1.5 rounded-full ${
                        verificationOutput.passed ? "bg-[#4cc38a]" : "bg-[#e5484d]"
                      }`}
                    />
                    {verificationOutput.passed ? "Passed" : "Failed"}
                  </span>
                )}
              </div>

              {verificationOutput && typeof verificationOutput !== "string" && (
                <div className="flex items-center gap-3 text-xs tabular-nums text-[#85858b]">
                  <span>Exit {verificationOutput.exit_code}</span>
                  <span>{formatDuration(verificationOutput.duration_ms)}</span>
                  {verificationOutput.timed_out && (
                    <span className="text-[#f39a9d]">Timed out</span>
                  )}
                </div>
              )}
            </div>

            {verificationOutput === null || verificationOutput === "" ? (
              <div className="p-4 text-xs text-[#85858b]">
                No verification output yet
              </div>
            ) : typeof verificationOutput === "string" ? (
              <pre className="font-code max-h-56 overflow-auto bg-[#0f0f10] p-3 text-xs text-[#ededed] whitespace-pre-wrap">
                {verificationOutput}
              </pre>
            ) : (
              <div>
                <div className="flex border-b border-white/[0.08] bg-[#141415] px-2 pt-2">
                  <button
                    type="button"
                    onClick={() => setActiveLogTab("pytest")}
                    className={`rounded-t-md px-3 py-1.5 text-xs font-medium transition-colors duration-150 ${
                      activeLogTab === "pytest"
                        ? "border border-b-0 border-white/[0.08] bg-[#0f0f10] text-[#ededed]"
                        : "text-[#85858b] hover:text-[#ededed]"
                    }`}
                  >
                    Pytest
                  </button>
                  <button
                    type="button"
                    onClick={() => setActiveLogTab("ruff")}
                    className={`rounded-t-md px-3 py-1.5 text-xs font-medium transition-colors duration-150 ${
                      activeLogTab === "ruff"
                        ? "border border-b-0 border-white/[0.08] bg-[#0f0f10] text-[#ededed]"
                        : "text-[#85858b] hover:text-[#ededed]"
                    }`}
                  >
                    Ruff
                  </button>
                </div>
                <pre className="font-code max-h-56 overflow-auto bg-[#0f0f10] p-3 text-xs text-[#ededed] whitespace-pre-wrap">
                  {activeLogTab === "pytest"
                    ? verificationOutput.pytest_output || "(empty)"
                    : verificationOutput.ruff_output || "(empty)"}
                </pre>
              </div>
            )}
          </section>

          {(isAwaitingApproval || isEscalatedHuman) && (
            <section className="rounded-xl border border-white/[0.08] bg-[#19191b] p-4">
              <label
                htmlFor="hitl-feedback"
                className="block text-[13px] font-medium text-[#ededed]"
              >
                Operator feedback (optional)
              </label>
              <p className="mt-0.5 text-xs text-[#85858b]">
                Sent to the coder agent when clicking Request Revision
              </p>
              <textarea
                id="hitl-feedback"
                rows={3}
                value={feedback}
                onChange={(e) => setFeedback(e.target.value)}
                placeholder="Describe what to change on the next revision"
                className="mt-2.5 w-full rounded-lg border border-white/[0.10] bg-[#141415] px-3 py-2 text-[13px] text-[#ededed] placeholder:text-[#85858b] transition-colors duration-150 hover:border-white/[0.16] focus-visible:border-[#3b82f6] focus-visible:outline-none"
              />
            </section>
          )}
        </div>
      </div>
    </div>
  );
}
