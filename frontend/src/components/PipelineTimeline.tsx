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

const FAILURE_EVENT_STYLES: Record<string, string> = {
  PATCH_GUARD_REJECTED: "border-orange-500/50 bg-orange-500/20 text-orange-200",
  PATCH_REJECTED: "border-orange-500/50 bg-orange-500/20 text-orange-200",
  SCHEMA_RETRY: "border-amber-500/50 bg-amber-500/20 text-amber-200",
  SCHEMA_VIOLATION: "border-amber-500/50 bg-amber-500/20 text-amber-200",
  INFRA_RETRY: "border-purple-500/50 bg-purple-500/20 text-purple-200",
  LOOP_DETECTED: "border-rose-500/50 bg-rose-500/20 text-rose-200",
  DUPLICATE_PATCH_LOOP: "border-rose-500/50 bg-rose-500/20 text-rose-200",
  PAUSED_INFRA_ERROR: "border-purple-500/50 bg-purple-500/20 text-purple-200",
  PAUSE_INFRA: "border-purple-500/50 bg-purple-500/20 text-purple-200",
  INFRA_LLM_UNAVAILABLE: "border-purple-500/50 bg-purple-500/20 text-purple-200",
  INFRA_DOCKER_UNAVAILABLE: "border-purple-500/50 bg-purple-500/20 text-purple-200",
  SANDBOX_TIMEOUT: "border-red-500/50 bg-red-500/20 text-red-200",
  VERIFICATION_FAILED: "border-rose-500/50 bg-rose-500/20 text-rose-200",
  UNREPRODUCIBLE: "border-zinc-500/50 bg-zinc-500/20 text-zinc-200",
  TOKEN_BUDGET_EXHAUSTED: "border-rose-500/50 bg-rose-500/20 text-rose-200",
  WORKSPACE_ERROR: "border-rose-500/50 bg-rose-500/20 text-rose-200",
  NODE_ERROR: "border-rose-500/50 bg-rose-500/20 text-rose-200",
  ESCALATE: "border-orange-500/50 bg-orange-500/20 text-orange-200",
  RETRY_CODER: "border-amber-500/50 bg-amber-500/20 text-amber-200",
};

function normaliseEventType(eventType: string): string {
  return eventType.trim().toUpperCase();
}

function isFailureOrRecoveryEvent(eventType: string): boolean {
  return normaliseEventType(eventType) in FAILURE_EVENT_STYLES;
}

function getEventBadgeStyle(eventType: string): string {
  const normalised = normaliseEventType(eventType);
  if (normalised in FAILURE_EVENT_STYLES) {
    return FAILURE_EVENT_STYLES[normalised];
  }
  if (
    normalised === "NODE_EXIT" ||
    normalised.includes("COMPLETED") ||
    normalised.includes("PASSED") ||
    normalised === "APPROVED" ||
    normalised === "HUMAN_DECISION"
  ) {
    return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
  }
  return "border-sky-500/30 bg-sky-500/10 text-sky-300";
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

const STAGE_CARD_CLASSES: Record<StageVisualState, string> = {
  completed: "border-emerald-500/40 bg-emerald-500/10 text-emerald-200",
  active: "border-sky-500/60 bg-sky-500/15 text-sky-200",
  waiting: "border-amber-500/50 bg-amber-500/15 text-amber-200",
  error: "border-rose-500/60 bg-rose-500/15 text-rose-200",
  pending: "border-slate-800 bg-slate-900/60 text-slate-400",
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
    <section className="rounded-lg border border-slate-800 bg-slate-900/70 p-4">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Pipeline State Machine &amp; Live Trace
          </h2>
          <p className="mt-0.5 text-xs text-slate-400">
            5-stage LangGraph execution trace with real-time recovery telemetry
          </p>
        </div>

        <div className="flex items-center gap-3 font-mono text-xs">
          <div className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-300">
            Tokens:{" "}
            <span className="font-semibold text-sky-300">
              {displayedTokens.toLocaleString("en-GB")}
            </span>
          </div>
          <div className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-300">
            Trace latency:{" "}
            <span className="font-semibold text-slate-100">
              {totalLatencyMs} ms
            </span>
          </div>
        </div>
      </div>

      <div className="mb-4 grid grid-cols-2 gap-2 sm:grid-cols-5">
        {STAGES.map((stage, index) => {
          const stageState = computeStageState(index, stage, events, status, failedNode);
          const stageLatency = events
            .filter((ev) => stage.nodes.includes(ev.node))
            .reduce((sum, ev) => sum + (ev.latency_ms || 0), 0);
          return (
            <div
              key={stage.id}
              data-stage-state={stageState}
              className={`rounded border px-3 py-2 transition ${STAGE_CARD_CLASSES[stageState]}`}
            >
              <div className="flex items-center justify-between">
                <span className="font-mono text-[10px] uppercase opacity-75">
                  0{index + 1}
                </span>
                <span className="font-mono text-[10px] uppercase">
                  {stageState}
                </span>
              </div>
              <div className="mt-1 text-xs font-semibold">{stage.label}</div>
              <div className="mt-1 font-mono text-[10px] opacity-80">
                {stageLatency} ms
              </div>
            </div>
          );
        })}
      </div>

      <div className="rounded border border-slate-800 bg-slate-950/80">
        <div className="flex items-center justify-between border-b border-slate-800 px-3 py-2">
          <span className="text-xs font-medium text-slate-300">
            SSE Event Timeline
          </span>
          <span className="font-mono text-[11px] text-slate-500">
            {events.length} events
          </span>
        </div>

        {events.length === 0 ? (
          <div className="px-3 py-6 text-center text-xs text-slate-500">
            Waiting for pipeline events...
          </div>
        ) : (
          <ul className="max-h-64 divide-y divide-slate-800/80 overflow-y-auto">
            {events.map((ev, idx) => {
              const highlighted = isFailureOrRecoveryEvent(ev.event_type);
              return (
                <li
                  key={`${ev.timestamp}-${ev.node}-${ev.event_type}-${idx}`}
                  className={`flex flex-col gap-1.5 px-3 py-2 text-xs sm:flex-row sm:items-center sm:justify-between ${
                    highlighted ? "bg-rose-950/20" : ""
                  }`}
                >
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <span className="font-mono text-[11px] text-slate-500">
                      {formatTimestamp(ev.timestamp)}
                    </span>
                    <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[11px] text-slate-300">
                      {ev.node}
                    </span>
                    <span
                      className={`rounded border px-1.5 py-0.5 font-mono text-[11px] font-medium ${getEventBadgeStyle(ev.event_type)}`}
                    >
                      {ev.event_type}
                    </span>
                    <span className="truncate text-slate-200">{ev.message}</span>
                  </div>

                  <div className="flex shrink-0 items-center gap-3 font-mono text-[11px] text-slate-400">
                    <span>{ev.latency_ms} ms</span>
                    <span className={ev.tokens_delta > 0 ? "text-sky-300" : "text-slate-500"}>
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
