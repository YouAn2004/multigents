import { Activity } from "lucide-react";
import type { RunStatus, TraceEvent } from "../types";

export interface PipelineTimelineProps {
  status: RunStatus;
  events: TraceEvent[];
  failedNode?: string | null;
  totalTokens?: number;
}

interface StageDefinition {
  id: string;
  label: string;
  nodes: string[];
}

const STAGES: StageDefinition[] = [
  { id: "triage", label: "Triage", nodes: ["prepare_workspace", "triage_agent"] },
  { id: "planner", label: "Planner", nodes: ["planner_agent"] },
  { id: "coder", label: "Coder", nodes: ["coder_agent"] },
  { id: "verifier", label: "Verifier", nodes: ["patch_and_verify"] },
  { id: "human_gate", label: "Human Gate", nodes: ["recovery_router", "human_gate", "finalize_export"] },
];

type EventTone = "success" | "warning" | "error" | "infra" | "neutral";

const FAILURE_EVENT_TONES: Record<string, EventTone> = {
  PATCH_GUARD_REJECTED: "warning",
  PATCH_REJECTED: "warning",
  SCHEMA_RETRY: "warning",
  SCHEMA_VIOLATION: "warning",
  RETRY_CODER: "warning",
  ESCALATE: "warning",
  INFRA_RETRY: "infra",
  PAUSED_INFRA_ERROR: "infra",
  PAUSE_INFRA: "infra",
  INFRA_LLM_UNAVAILABLE: "infra",
  INFRA_DOCKER_UNAVAILABLE: "infra",
  LOOP_DETECTED: "error",
  DUPLICATE_PATCH_LOOP: "error",
  SANDBOX_TIMEOUT: "error",
  VERIFICATION_FAILED: "error",
  TOKEN_BUDGET_EXHAUSTED: "error",
  WORKSPACE_ERROR: "error",
  NODE_ERROR: "error",
  UNREPRODUCIBLE: "neutral",
};

const EVENT_TONE_CLASSES: Record<EventTone, string> = {
  success: "border-[#4cc38a]/25 bg-[#4cc38a]/10 text-[#4cc38a]",
  warning: "border-[#e5a93c]/25 bg-[#e5a93c]/10 text-[#e5a93c]",
  error: "border-[#e5484d]/30 bg-[#e5484d]/10 text-[#f39a9d]",
  infra: "border-[#3b82f6]/30 bg-[#3b82f6]/10 text-[#93c5fd]",
  neutral: "border-white/[0.10] bg-[#232325] text-[#a1a1a6]",
};

function normaliseEventType(eventType: string): string {
  return eventType.trim().toUpperCase();
}

function isFailureOrRecoveryEvent(eventType: string): boolean {
  return normaliseEventType(eventType) in FAILURE_EVENT_TONES;
}

function getEventTone(eventType: string): EventTone {
  const normalised = normaliseEventType(eventType);
  if (normalised in FAILURE_EVENT_TONES) {
    return FAILURE_EVENT_TONES[normalised];
  }
  if (
    normalised === "NODE_EXIT" ||
    normalised.includes("COMPLETED") ||
    normalised.includes("PASSED") ||
    normalised === "APPROVED" ||
    normalised === "HUMAN_DECISION"
  ) {
    return "success";
  }
  return "neutral";
}

function getStageIndexForNode(node: string): number {
  return STAGES.findIndex((stage) => stage.nodes.includes(node));
}

type StageVisualState = "completed" | "active" | "error" | "waiting" | "pending";

function computeStageState(
  stageIndex: number,
  stage: StageDefinition,
  events: TraceEvent[],
  status: RunStatus,
  failedNode?: string | null
): StageVisualState {
  const stageEvents = events.filter((ev) => stage.nodes.includes(ev.node));
  const lastEvent = events.length > 0 ? events[events.length - 1] : null;
  const activeStageIndex = lastEvent ? getStageIndexForNode(lastEvent.node) : -1;

  if (failedNode && stage.nodes.includes(failedNode)) {
    return "error";
  }

  if (
    stageEvents.some((ev) => isFailureOrRecoveryEvent(ev.event_type)) &&
    (status === "PAUSED_INFRA_ERROR" || status === "ESCALATED_HUMAN") &&
    stageIndex === activeStageIndex
  ) {
    return "error";
  }

  if (stage.id === "human_gate") {
    if (
      status === "AWAITING_APPROVAL" ||
      status === "ESCALATED_HUMAN" ||
      status === "PAUSED_INFRA_ERROR"
    ) {
      return "waiting";
    }
    if (status === "APPROVED" || status === "REJECTED") {
      return "completed";
    }
  }

  if (status === "APPROVED" && stageIndex <= 4) {
    return "completed";
  }

  const isTerminalStageExit =
    lastEvent !== null &&
    normaliseEventType(lastEvent.event_type) === "NODE_EXIT" &&
    lastEvent.node === stage.nodes[stage.nodes.length - 1];

  if (status === "RUNNING" && stageIndex === activeStageIndex && !isTerminalStageExit) {
    return "active";
  }

  if (stageEvents.length > 0) {
    return "completed";
  }

  if (stageIndex < activeStageIndex) {
    return "completed";
  }

  return "pending";
}

const STAGE_DOT_CLASSES: Record<StageVisualState, string> = {
  completed: "bg-[#4cc38a]",
  active: "bg-[#3b82f6] animate-live-dot",
  waiting: "bg-[#e5a93c]",
  error: "bg-[#e5484d]",
  pending: "bg-[#85858b]/40",
};

const STAGE_BAR_CLASSES: Record<StageVisualState, string> = {
  completed: "bg-[#4cc38a]",
  active: "bg-[#3b82f6]",
  waiting: "bg-[#e5a93c]",
  error: "bg-[#e5484d]",
  pending: "bg-white/[0.08]",
};

const STAGE_STATE_LABELS: Record<StageVisualState, string> = {
  completed: "Done",
  active: "Running",
  waiting: "Waiting",
  error: "Failed",
  pending: "Idle",
};

const STAGE_STATE_TEXT: Record<StageVisualState, string> = {
  completed: "text-[#4cc38a]",
  active: "text-[#93c5fd]",
  waiting: "text-[#e5a93c]",
  error: "text-[#f39a9d]",
  pending: "text-[#85858b]",
};

function formatTimestamp(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) {
    return iso;
  }
  return parsed.toISOString().slice(11, 19);
}

export function PipelineTimeline({
  status,
  events,
  failedNode,
  totalTokens,
}: PipelineTimelineProps) {
  const cumulativeEventTokens = events.reduce((sum, ev) => sum + (ev.tokens_delta || 0), 0);
  const displayedTokens = Math.max(cumulativeEventTokens, totalTokens ?? 0);
  const totalLatencyMs = events.reduce((sum, ev) => sum + (ev.latency_ms || 0), 0);

  return (
    <section className="rounded-xl border border-white/[0.08] bg-[#19191b] p-5">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-2">
          <Activity className="h-4 w-4 text-[#85858b]" strokeWidth={1.5} />
          <h2 className="text-sm font-medium text-[#ededed]">Pipeline trace</h2>
        </div>

        <div className="flex items-center gap-4 font-mono text-xs tabular-nums">
          <span className="text-[#85858b]">
            Tokens{" "}
            <span className="font-medium text-[#ededed]">
              {displayedTokens.toLocaleString("en-GB")}
            </span>
          </span>
          <span className="h-3 w-px bg-white/[0.08]" aria-hidden="true" />
          <span className="text-[#85858b]">
            Latency{" "}
            <span className="font-medium text-[#ededed]">
              {totalLatencyMs} ms
            </span>
          </span>
        </div>
      </div>

      {/* Moment 1: Connected 5-stage state-machine rail with latency share bars */}
      <div className="mb-4 grid grid-cols-2 gap-3 sm:grid-cols-5">
        {STAGES.map((stage, index) => {
          const stageState = computeStageState(index, stage, events, status, failedNode);
          const stageLatency = events
            .filter((ev) => stage.nodes.includes(ev.node))
            .reduce((sum, ev) => sum + (ev.latency_ms || 0), 0);
          const latencyRatio =
            totalLatencyMs > 0
              ? Math.max(stageLatency > 0 ? 8 : 0, Math.round((stageLatency / totalLatencyMs) * 100))
              : stageState === "completed" || stageState === "waiting"
                ? 100
                : 0;

          return (
            <div
              key={stage.id}
              data-stage-state={stageState}
              className={`relative flex flex-col justify-between overflow-hidden rounded-lg border p-3 transition-colors duration-150 ${
                stageState === "active"
                  ? "border-[#3b82f6]/40 bg-[#232325]"
                  : stageState === "error"
                    ? "border-[#e5484d]/30 bg-[#1f1718]"
                    : "border-white/[0.08] bg-[#141415]"
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2">
                  <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${STAGE_DOT_CLASSES[stageState]}`} />
                  <span className="text-[13px] font-medium text-[#ededed]">
                    {stage.label}
                  </span>
                </span>
                <span className={`font-mono text-[11px] ${STAGE_STATE_TEXT[stageState]}`}>
                  {STAGE_STATE_LABELS[stageState]}
                </span>
              </div>

              <div className="mt-3 flex items-center justify-between font-mono text-[11px] tabular-nums text-[#85858b]">
                <span>0{index + 1}</span>
                <span>{stageLatency} ms</span>
              </div>

              <div className="mt-2 h-0.5 w-full overflow-hidden rounded bg-white/[0.06]">
                <div
                  className={`h-full ${STAGE_BAR_CLASSES[stageState]}`}
                  style={{ width: `${latencyRatio}%` }}
                />
              </div>
            </div>
          );
        })}
      </div>

      <div className="overflow-hidden rounded-lg border border-white/[0.08] bg-[#141415]">
        <div className="flex items-center justify-between border-b border-white/[0.08] px-4 py-2">
          <span className="text-xs font-medium text-[#a1a1a6]">
            Event log
          </span>
          <span className="font-mono text-xs tabular-nums text-[#85858b]">
            {events.length} events
          </span>
        </div>

        {events.length === 0 ? (
          <div className="px-4 py-8 text-center text-xs text-[#85858b]">
            Waiting for events
          </div>
        ) : (
          <ul className="max-h-64 divide-y divide-white/[0.06] overflow-y-auto">
            {events.map((ev, idx) => {
              const tone = getEventTone(ev.event_type);
              const highlighted = isFailureOrRecoveryEvent(ev.event_type);
              return (
                <li
                  key={`${ev.timestamp}-${ev.node}-${ev.event_type}-${idx}`}
                  className={`flex flex-col gap-2 px-4 py-2 text-xs sm:flex-row sm:items-center sm:justify-between ${
                    highlighted ? "bg-[#e5484d]/[0.04]" : ""
                  }`}
                >
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <span className="font-mono text-[11px] tabular-nums text-[#85858b]">
                      {formatTimestamp(ev.timestamp)}
                    </span>
                    <span className="rounded border border-white/[0.08] bg-[#19191b] px-2 py-0.5 font-mono text-[11px] text-[#a1a1a6]">
                      {ev.node}
                    </span>
                    <span
                      data-event-tone={tone}
                      className={`rounded border px-2 py-0.5 font-mono text-[11px] font-medium ${EVENT_TONE_CLASSES[tone]}`}
                    >
                      {ev.event_type}
                    </span>
                    <span className="truncate text-[#ededed]">{ev.message}</span>
                  </div>

                  <div className="flex shrink-0 items-center gap-4 font-mono text-[11px] tabular-nums">
                    <span className="text-[#85858b]">{ev.latency_ms} ms</span>
                    <span className={ev.tokens_delta > 0 ? "text-[#ededed]" : "text-[#85858b]"}>
                      +{ev.tokens_delta} tok
                    </span>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </section>
  );
}
