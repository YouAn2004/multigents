import { Fragment } from "react";
import { Activity } from "lucide-react";
import { formatDuration } from "../format";
import type { RunStatus, TraceEvent } from "../types";

export interface PipelineTimelineProps {
  status: RunStatus;
  events: TraceEvent[];
  failedNode?: string | null;
  totalTokens?: number;
  section?: "all" | "stepper" | "events";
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

const STAGE_STATE_LABELS: Record<StageVisualState, string> = {
  completed: "Done",
  active: "Running",
  waiting: "Waiting",
  error: "Failed",
  pending: "Pending",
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
  section = "all",
}: PipelineTimelineProps) {
  const cumulativeEventTokens = events.reduce((sum, ev) => sum + (ev.tokens_delta || 0), 0);
  const displayedTokens = Math.max(cumulativeEventTokens, totalTokens ?? 0);
  const totalLatencyMs = events.reduce((sum, ev) => sum + (ev.latency_ms || 0), 0);

  const showStepper = section === "all" || section === "stepper";
  const showEvents = section === "all" || section === "events";

  const stageStates = STAGES.map((stage, index) => ({
    stage,
    state: computeStageState(index, stage, events, status, failedNode),
    latency: events
      .filter((ev) => stage.nodes.includes(ev.node))
      .reduce((sum, ev) => sum + (ev.latency_ms || 0), 0),
  }));

  return (
    <div className="space-y-4">
      {showStepper && (
        <section
          aria-label="Pipeline stages"
          className="rounded-xl border border-white/[0.08] bg-[#19191b] px-4 py-3"
        >
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
            {stageStates.map(({ stage, state, latency }, index) => (
              <Fragment key={stage.id}>
                <div
                  data-stage-state={state}
                  className={`flex min-w-0 flex-1 items-center justify-between gap-2 rounded-lg border px-3 py-2 transition-colors duration-150 ${
                    state === "active"
                      ? "border-[#3b82f6]/40 bg-[#232325]"
                      : state === "error"
                        ? "border-[#e5484d]/30 bg-[#1f1718]"
                        : "border-white/[0.06] bg-[#141415]"
                  }`}
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <span className={`h-2 w-2 shrink-0 rounded-full ${STAGE_DOT_CLASSES[state]}`} />
                    <div className="min-w-0">
                      <div className="truncate text-[13px] font-medium text-[#ededed]">
                        {stage.label}
                      </div>
                      <div className={`text-[11px] ${STAGE_STATE_TEXT[state]}`}>
                        {STAGE_STATE_LABELS[state]}
                      </div>
                    </div>
                  </div>
                  <span className="shrink-0 text-xs tabular-nums text-[#85858b]">
                    {latency > 0 ? formatDuration(latency) : ""}
                  </span>
                </div>

                {index < stageStates.length - 1 && (
                  <div
                    aria-hidden="true"
                    className={`hidden h-px w-4 shrink-0 sm:block ${
                      state === "completed" ? "bg-[#4cc38a]/40" : "bg-white/[0.10]"
                    }`}
                  />
                )}
              </Fragment>
            ))}
          </div>
        </section>
      )}

      {showEvents && (
        <section className="overflow-hidden rounded-xl border border-white/[0.08] bg-[#19191b]">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.08] px-5 py-3">
            <div className="flex items-center gap-2">
              <Activity className="h-4 w-4 text-[#85858b]" strokeWidth={1.5} />
              <h2 className="text-sm font-medium text-[#ededed]">Live trace</h2>
              <span className="text-xs tabular-nums text-[#85858b]">
                {events.length} events
              </span>
            </div>

            <div className="flex items-center gap-4 text-xs tabular-nums">
              <span className="text-[#85858b]">
                Tokens{" "}
                <span className="font-medium text-[#ededed]">
                  {displayedTokens.toLocaleString("en-GB")}
                </span>
              </span>
              <span className="h-3 w-px bg-white/[0.08]" aria-hidden="true" />
              <span className="text-[#85858b]">
                Trace latency{" "}
                <span className="font-medium text-[#ededed]">
                  {formatDuration(totalLatencyMs)}
                </span>
              </span>
            </div>
          </div>

          {events.length === 0 ? (
            <div className="px-5 py-12 text-center text-xs text-[#85858b]">
              Waiting for pipeline events
            </div>
          ) : (
            <ul className="max-h-[480px] divide-y divide-white/[0.06] overflow-y-auto bg-[#141415]">
              {events.map((ev, idx) => {
                const tone = getEventTone(ev.event_type);
                const highlighted = isFailureOrRecoveryEvent(ev.event_type);
                return (
                  <li
                    key={`${ev.timestamp}-${ev.node}-${ev.event_type}-${idx}`}
                    className={`flex flex-col gap-2 px-5 py-3 text-xs sm:flex-row sm:items-center sm:justify-between ${
                      highlighted ? "bg-[#e5484d]/[0.04]" : ""
                    }`}
                  >
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <span className="text-xs tabular-nums text-[#85858b]">
                        {formatTimestamp(ev.timestamp)}
                      </span>
                      <span className="rounded-md border border-white/[0.08] bg-[#19191b] px-2 py-0.5 text-[11px] text-[#a1a1a6]">
                        {ev.node}
                      </span>
                      <span
                        data-event-tone={tone}
                        className={`rounded-md border px-2 py-0.5 text-[11px] font-medium ${EVENT_TONE_CLASSES[tone]}`}
                      >
                        {ev.event_type}
                      </span>
                      <span className="text-[13px] text-[#ededed]">{ev.message}</span>
                    </div>

                    <div className="flex shrink-0 items-center gap-4 text-xs tabular-nums">
                      <span className="text-[#85858b]">{formatDuration(ev.latency_ms)}</span>
                      <span className={ev.tokens_delta > 0 ? "text-[#ededed]" : "text-[#85858b]"}>
                        +{ev.tokens_delta.toLocaleString("en-GB")} tok
                      </span>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </section>
      )}
    </div>
  );
}
