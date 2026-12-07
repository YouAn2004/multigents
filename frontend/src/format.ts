import type { RunStatus } from "./types";

export function formatDuration(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) {
    return "0 ms";
  }
  if (ms < 1000) {
    return `${Math.round(ms)} ms`;
  }
  if (ms < 60000) {
    return `${(ms / 1000).toFixed(1)}s`;
  }
  const minutes = Math.floor(ms / 60000);
  const seconds = Math.round((ms % 60000) / 1000);
  if (seconds === 60) {
    return `${minutes + 1}m 0s`;
  }
  return `${minutes}m ${seconds}s`;
}

export function formatShortRepo(repoPath: string): string {
  const trimmed = repoPath.trim();
  if (!trimmed) {
    return "Repository";
  }
  if (trimmed.startsWith("benchmark:")) {
    return trimmed.slice("benchmark:".length).trim() || trimmed;
  }
  const segments = trimmed.split(/[\\/]+/).filter(Boolean);
  return segments.length > 0 ? segments[segments.length - 1] : trimmed;
}

const RUN_STATUS_LABELS: Record<RunStatus, string> = {
  QUEUED: "Queued",
  RUNNING: "Running",
  AWAITING_APPROVAL: "Awaiting approval",
  APPROVED: "Approved",
  REJECTED: "Rejected",
  PAUSED_INFRA_ERROR: "Infra paused",
  UNREPRODUCIBLE: "Unreproducible",
  ESCALATED_HUMAN: "Needs review",
};

export function formatRunStatus(status: RunStatus): string {
  return RUN_STATUS_LABELS[status] ?? status;
}

export interface DiffMeta {
  fileName: string | null;
  added: number;
  removed: number;
}

export function parseDiffMeta(diff: string): DiffMeta {
  if (!diff) {
    return { fileName: null, added: 0, removed: 0 };
  }
  let fileName: string | null = null;
  let added = 0;
  let removed = 0;

  for (const line of diff.split(/\r?\n/)) {
    if (line.startsWith("+++ ")) {
      if (fileName === null) {
        const raw = line.slice(4).trim();
        fileName = raw.startsWith("b/") ? raw.slice(2) : raw;
      }
      continue;
    }
    if (line.startsWith("--- ")) {
      continue;
    }
    if (line.startsWith("+")) {
      added += 1;
    } else if (line.startsWith("-")) {
      removed += 1;
    }
  }

  return { fileName, added, removed };
}
