import { useState } from "react";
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

function getDiffLineClass(line: string): string {
  if (line.startsWith("+++") || line.startsWith("---")) {
    return "bg-slate-900/90 text-slate-400 font-semibold";
  }
  if (line.startsWith("@@")) {
    return "bg-sky-950/50 text-sky-300";
  }
  if (line.startsWith("+")) {
    return "bg-emerald-950/60 text-emerald-300";
  }
  if (line.startsWith("-")) {
    return "bg-rose-950/60 text-rose-300";
  }
  return "text-slate-300";
}

function renderVerificationSection(verificationOutput: VerificationResult | string | null) {
  if (verificationOutput === null || verificationOutput === "") {
    return (
      <p className="text-xs text-slate-500">
        No sandbox verification output recorded yet.
      </p>
    );
  }

  if (typeof verificationOutput === "string") {
    return (
      <pre className="max-h-48 overflow-auto rounded border border-slate-800 bg-slate-950 p-3 font-mono text-xs text-slate-200 whitespace-pre-wrap">
        {verificationOutput}
      </pre>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2 font-mono text-xs">
        <span
          className={`rounded border px-2 py-0.5 font-semibold ${
            verificationOutput.passed
              ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
              : "border-rose-500/40 bg-rose-500/15 text-rose-300"
          }`}
        >
          {verificationOutput.passed ? "VERIFIED PASS" : "VERIFICATION FAILED"}
        </span>
        <span className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-slate-300">
          exit {verificationOutput.exit_code}
        </span>
        <span className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-slate-300">
          {verificationOutput.duration_ms} ms
        </span>
        {verificationOutput.timed_out && (
          <span className="rounded border border-red-500/40 bg-red-500/15 px-2 py-0.5 text-red-300">
            TIMED OUT
          </span>
        )}
      </div>

      <div className="grid gap-3 lg:grid-cols-2">
        <div>
          <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            pytest output
          </div>
          <pre className="max-h-48 overflow-auto rounded border border-slate-800 bg-slate-950 p-2.5 font-mono text-xs text-slate-200 whitespace-pre-wrap">
            {verificationOutput.pytest_output || "(empty)"}
          </pre>
        </div>

        <div>
          <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            ruff output
          </div>
          <pre className="max-h-48 overflow-auto rounded border border-slate-800 bg-slate-950 p-2.5 font-mono text-xs text-slate-200 whitespace-pre-wrap">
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
    <section className="space-y-4 rounded-lg border border-slate-800 bg-slate-900/70 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
        <div>
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Verification &amp; Human Review Gate
          </h2>
          <p className="mt-0.5 text-xs text-slate-400">
            Revision round {revisionRound} of {maxRevisionRounds}
          </p>
        </div>

        <span className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1 font-mono text-xs text-slate-200">
          {status}
        </span>
      </div>

      <div>
        <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
          Root-cause diagnosis
        </h3>
        <div className="rounded border border-slate-800 bg-slate-950/90 p-3 text-xs leading-relaxed text-slate-200">
          {diagnosis || "Diagnosis not yet generated."}
        </div>
      </div>

      <div>
        <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
          Proposed patch diff
        </h3>
        {diffLines.length === 0 ? (
          <div className="rounded border border-slate-800 bg-slate-950/90 p-3 text-xs text-slate-500">
            No unified diff available for this state.
          </div>
        ) : (
          <div className="max-h-72 overflow-auto rounded border border-slate-800 bg-slate-950 font-mono text-xs">
            {diffLines.map((line, index) => (
              <div
                key={`${index}-${line.slice(0, 16)}`}
                className={`px-3 py-0.5 whitespace-pre ${getDiffLineClass(line)}`}
              >
                {line || " "}
              </div>
            ))}
          </div>
        )}
      </div>

      <div>
        <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
          Sandbox verification output
        </h3>
        {renderVerificationSection(verificationOutput)}
      </div>

      {isInteractiveGate ? (
        <div className="space-y-3 border-t border-slate-800 pt-3">
          {(isAwaitingApproval || isEscalatedHuman) && (
            <div>
              <label
                htmlFor="hitl-feedback"
                className="mb-1 block text-xs font-medium text-slate-300"
              >
                Operator feedback (optional for Request Revision or Reject)
              </label>
              <textarea
                id="hitl-feedback"
                rows={2}
                value={feedback}
                onChange={(e) => setFeedback(e.target.value)}
                placeholder="Provide guidance for the next repair revision..."
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-600 focus:border-sky-500 focus:outline-none"
              />
            </div>
          )}

          {isAwaitingApproval && createBranchOption && (
            <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-300">
              <input
                type="checkbox"
                checked={createBranch}
                onChange={(e) => setCreateBranch(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-950 text-emerald-500 focus:ring-emerald-500"
              />
              Create local branch
            </label>
          )}

          <div className="flex flex-wrap items-center gap-2">
            {isAwaitingApproval && (
              <button
                type="button"
                disabled={isSubmitting}
                onClick={() => void handleAction("APPROVE")}
                className="rounded bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-emerald-500 disabled:cursor-not-allowed disabled:opacity-50"
              >
                Approve &amp; Export Patch
              </button>
            )}

            {isPausedInfra && (
              <button
                type="button"
                disabled={isSubmitting}
                onClick={() => void handleAction("RETRY_FROM_CHECKPOINT")}
                className="rounded bg-purple-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-purple-500 disabled:cursor-not-allowed disabled:opacity-50"
              >
                Resume from Checkpoint
              </button>
            )}

            {(isAwaitingApproval || isEscalatedHuman) && (
              <button
                type="button"
                disabled={!canRevise || isSubmitting}
                onClick={() => void handleAction("REVISE")}
                title={
                  canRevise
                    ? "Return patch to planner and coder with feedback"
                    : "Maximum revision rounds reached"
                }
                className="rounded border border-amber-500/50 bg-amber-500/15 px-3 py-1.5 text-xs font-semibold text-amber-200 transition hover:bg-amber-500/25 disabled:cursor-not-allowed disabled:opacity-40"
              >
                Request Revision
              </button>
            )}

            <button
              type="button"
              disabled={isSubmitting}
              onClick={() => void handleAction("REJECT")}
              className="rounded border border-rose-500/50 bg-rose-500/15 px-3 py-1.5 text-xs font-semibold text-rose-200 transition hover:bg-rose-500/25 disabled:cursor-not-allowed disabled:opacity-50"
            >
              Reject
            </button>
          </div>

          {!canRevise && (isAwaitingApproval || isEscalatedHuman) && (
            <p className="text-[11px] text-amber-300/90">
              Revision limit reached ({revisionRound}/{maxRevisionRounds}). Only{" "}
              {isAwaitingApproval ? "Approve or Reject" : "Reject"} remains available.
            </p>
          )}
        </div>
      ) : (
        <div className="rounded border border-slate-800 bg-slate-950/70 px-3 py-2.5 text-xs text-slate-400">
          {status === "APPROVED" && (
            <div className="space-y-1 text-emerald-300">
              <p className="font-medium">Patch approved and exported.</p>
              {exportPatchPath && (
                <p className="font-mono text-[11px] text-slate-300">
                  Patch file: {exportPatchPath}
                </p>
              )}
              {exportBranchName && (
                <p className="font-mono text-[11px] text-slate-300">
                  Local branch: {exportBranchName}
                </p>
              )}
            </div>
          )}
          {status === "REJECTED" && (
            <p className="text-rose-300">Run rejected by operator.</p>
          )}
          {status === "UNREPRODUCIBLE" && (
            <p className="text-zinc-300">
              Failure could not be reproduced in the baseline sandbox check.
            </p>
          )}
          {(status === "QUEUED" || status === "RUNNING") && (
            <p>
              Pipeline execution is active. Review controls will unlock when the run reaches a human gate.
            </p>
          )}
        </div>
      )}
    </section>
  );
}
