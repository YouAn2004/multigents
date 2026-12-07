import { useState } from "react";
import { Check, FileDiff, GitBranch, RotateCcw, ShieldAlert, X } from "lucide-react";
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

function renderVerificationSection(verificationOutput: VerificationResult | string | null) {
  if (verificationOutput === null || verificationOutput === "") {
    return (
      <p className="text-xs text-[#85858b]">
        No verification output yet
      </p>
    );
  }

  if (typeof verificationOutput === "string") {
    return (
      <pre className="max-h-48 overflow-auto rounded-lg border border-white/[0.08] bg-[#0f0f10] p-3 font-mono text-xs text-[#ededed] whitespace-pre-wrap">
        {verificationOutput}
      </pre>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-3 font-mono text-xs tabular-nums">
        <span
          className={`flex items-center gap-2 rounded border px-2 py-1 font-medium ${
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
          {verificationOutput.passed ? "Verified pass" : "Verification failed"}
        </span>
        <span className="text-[#a1a1a6]">exit {verificationOutput.exit_code}</span>
        <span className="text-[#85858b]">{verificationOutput.duration_ms} ms</span>
        {verificationOutput.timed_out && (
          <span className="rounded border border-[#e5484d]/30 bg-[#e5484d]/10 px-2 py-0.5 text-[#f39a9d]">
            Timed out
          </span>
        )}
      </div>

      <div className="grid gap-3 lg:grid-cols-2">
        <div className="space-y-2">
          <div className="text-xs font-medium text-[#a1a1a6]">Pytest</div>
          <pre className="max-h-48 overflow-auto rounded-lg border border-white/[0.08] bg-[#0f0f10] p-3 font-mono text-xs text-[#ededed] whitespace-pre-wrap">
            {verificationOutput.pytest_output || "(empty)"}
          </pre>
        </div>

        <div className="space-y-2">
          <div className="text-xs font-medium text-[#a1a1a6]">Ruff</div>
          <pre className="max-h-48 overflow-auto rounded-lg border border-white/[0.08] bg-[#0f0f10] p-3 font-mono text-xs text-[#ededed] whitespace-pre-wrap">
            {verificationOutput.ruff_output || "(empty)"}
          </pre>
        </div>
      </div>
    </div>
  );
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

  const isAwaitingApproval = status === "AWAITING_APPROVAL";
  const isEscalatedHuman = status === "ESCALATED_HUMAN";
  const isPausedInfra = status === "PAUSED_INFRA_ERROR";
  const isInteractiveGate = isAwaitingApproval || isEscalatedHuman || isPausedInfra;
  const canRevise = revisionRound < maxRevisionRounds;

  const trimmedFeedback = feedback.trim();
  const diffLines = diff ? diff.split(/\r?\n/) : [];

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
    <section className="space-y-5 rounded-xl border border-white/[0.08] bg-[#19191b] p-5">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.08] pb-4">
        <div className="flex items-center gap-2">
          <ShieldAlert className="h-4 w-4 text-[#85858b]" strokeWidth={1.5} />
          <div>
            <h2 className="text-sm font-medium text-[#ededed]">Human review gate</h2>
            <p className="font-mono text-xs tabular-nums text-[#85858b]">
              Revision {revisionRound} of {maxRevisionRounds}
            </p>
          </div>
        </div>

        <span className="rounded border border-white/[0.10] bg-[#141415] px-2.5 py-1 font-mono text-xs text-[#ededed]">
          {status}
        </span>
      </div>

      <div className="space-y-2">
        <h3 className="text-xs font-medium text-[#a1a1a6]">Root-cause diagnosis</h3>
        <div className="rounded-lg border border-white/[0.08] bg-[#141415] p-3 text-[13px] leading-relaxed text-[#ededed] whitespace-pre-wrap">
          {diagnosis || "Diagnosis pending"}
        </div>
      </div>

      {/* Moment 2: Unified diff workbench */}
      <div className="space-y-2">
        <div className="flex items-center justify-between">
          <h3 className="flex items-center gap-2 text-xs font-medium text-[#a1a1a6]">
            <FileDiff className="h-3.5 w-3.5 text-[#85858b]" strokeWidth={1.5} />
            <span>Proposed diff</span>
          </h3>
          {diffLines.length > 0 && (
            <span className="font-mono text-[11px] tabular-nums text-[#85858b]">
              {diffLines.length} lines
            </span>
          )}
        </div>
        {diffLines.length === 0 ? (
          <div className="rounded-lg border border-white/[0.08] bg-[#0f0f10] p-3 text-xs text-[#85858b]">
            No unified diff available
          </div>
        ) : (
          <div className="max-h-72 overflow-auto rounded-lg border border-white/[0.08] bg-[#0f0f10] font-mono text-xs">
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
      </div>

      <div className="space-y-2">
        <h3 className="text-xs font-medium text-[#a1a1a6]">Verification output</h3>
        {renderVerificationSection(verificationOutput)}
      </div>

      {isInteractiveGate ? (
        <div className="space-y-4 border-t border-white/[0.08] pt-4">
          {(isAwaitingApproval || isEscalatedHuman) && (
            <div className="space-y-2">
              <label
                htmlFor="hitl-feedback"
                className="block text-xs text-[#a1a1a6]"
              >
                Operator feedback (optional)
              </label>
              <textarea
                id="hitl-feedback"
                rows={2}
                value={feedback}
                onChange={(e) => setFeedback(e.target.value)}
                placeholder="Guidance for the next revision"
                className="w-full rounded-lg border border-white/[0.08] bg-[#141415] px-3 py-2 text-[13px] text-[#ededed] placeholder:text-[#85858b] transition-colors duration-150 hover:border-white/[0.14] focus-visible:border-[#3b82f6] focus-visible:outline-none"
              />
            </div>
          )}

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
                <Check className="h-4 w-4" strokeWidth={1.5} />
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
              className="flex h-9 items-center gap-2 rounded-lg border border-white/[0.08] bg-transparent px-4 text-[13px] font-medium text-[#a1a1a6] transition-colors duration-150 hover:border-[#e5484d]/40 hover:bg-[#e5484d]/10 hover:text-[#f39a9d] active:scale-[0.98] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#e5484d] disabled:cursor-not-allowed disabled:opacity-40"
            >
              <X className="h-4 w-4" strokeWidth={1.5} />
              <span>Reject</span>
            </button>
          </div>

          {!canRevise && (isAwaitingApproval || isEscalatedHuman) && (
            <p className="font-mono text-xs tabular-nums text-[#e5a93c]">
              Revision limit reached ({revisionRound}/{maxRevisionRounds}). Only{" "}
              {isAwaitingApproval ? "Approve or Reject" : "Reject"} remains available
            </p>
          )}
        </div>
      ) : (
        <div className="rounded-lg border border-white/[0.08] bg-[#141415] px-4 py-3 text-xs text-[#a1a1a6]">
          {status === "APPROVED" && (
            <div className="space-y-1 text-[#4cc38a]">
              <p className="font-medium">Patch approved and exported</p>
              {exportPatchPath && (
                <p className="font-mono text-xs text-[#a1a1a6]">
                  Patch file: {exportPatchPath}
                </p>
              )}
              {exportBranchName && (
                <p className="font-mono text-xs text-[#a1a1a6]">
                  Local branch: {exportBranchName}
                </p>
              )}
            </div>
          )}
          {status === "REJECTED" && (
            <p className="text-[#f39a9d]">Rejected by operator</p>
          )}
          {status === "UNREPRODUCIBLE" && (
            <p className="text-[#a1a1a6]">
              Baseline tests already passed in the sandbox
            </p>
          )}
          {(status === "QUEUED" || status === "RUNNING") && (
            <p>
              Pipeline running. Review controls unlock at the human gate
            </p>
          )}
        </div>
      )}
    </section>
  );
}
