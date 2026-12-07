import "@testing-library/jest-dom";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { createRun } from "../api";
import { NewRunModal } from "../components/NewRunModal";
import { PipelineTimeline } from "../components/PipelineTimeline";
import { ReviewPanel } from "../components/ReviewPanel";
import { Sidebar } from "../components/Sidebar";
import type { BenchmarkCase, HealthResponse, RunRecord, TraceEvent } from "../types";

const sampleDiff = [
  "--- a/src/calculator.py",
  "+++ b/src/calculator.py",
  "@@ -1,3 +1,3 @@",
  " def divide(a: float, b: float) -> float:",
  "-    return a / b",
  "+    if b == 0:",
  "+        raise ValueError('Cannot divide by zero')",
  "+    return a / b",
].join("\n");

const sampleVerification = {
  passed: true,
  pytest_output: "2 passed in 0.14s",
  ruff_output: "All checks passed!",
  duration_ms: 140,
  exit_code: 0,
  timed_out: false,
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe("MultiGents Dashboard", () => {
  it("enables Approve only on AWAITING_APPROVAL and hides Approve on ESCALATED_HUMAN", async () => {
    const user = userEvent.setup();
    const onDecision = vi.fn();

    const { rerender } = render(
      <ReviewPanel
        status="AWAITING_APPROVAL"
        revisionRound={0}
        maxRevisionRounds={3}
        diff={sampleDiff}
        diagnosis="Missing zero-divisor guard in divide()."
        verificationOutput={sampleVerification}
        onDecision={onDecision}
        createBranchOption={true}
      />
    );

    const approveButton = screen.getByRole("button", { name: /approve & export patch/i });
    expect(approveButton).toBeEnabled();
    expect(screen.getByRole("button", { name: /request revision/i })).toBeEnabled();
    expect(screen.getByRole("button", { name: /reject/i })).toBeEnabled();

    const branchCheckbox = screen.getByRole("checkbox", { name: /create local branch/i });
    await user.click(branchCheckbox);
    await user.click(approveButton);
    expect(onDecision).toHaveBeenCalledWith({
      action: "APPROVE",
      create_branch: true,
    });

    // ESCALATED_HUMAN must never render any Approve control (0% unverified patch leakage).
    rerender(
      <ReviewPanel
        status="ESCALATED_HUMAN"
        revisionRound={1}
        maxRevisionRounds={3}
        diff=""
        diagnosis="Patch guard rejected edit outside allowed_files."
        verificationOutput={{
          passed: false,
          pytest_output: "1 failed",
          ruff_output: "1 error",
          duration_ms: 95,
          exit_code: 1,
          timed_out: false,
        }}
        onDecision={onDecision}
        createBranchOption={true}
      />
    );

    expect(screen.queryByRole("button", { name: /approve/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: /create local branch/i })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /request revision/i })).toBeEnabled();
    expect(screen.getByRole("button", { name: /reject/i })).toBeEnabled();

    // Terminal status must not show active approve, revise or resume controls.
    rerender(
      <ReviewPanel
        status="APPROVED"
        revisionRound={0}
        maxRevisionRounds={3}
        diff={sampleDiff}
        diagnosis="Fixed division by zero."
        verificationOutput={sampleVerification}
        onDecision={onDecision}
      />
    );

    expect(screen.queryByRole("button", { name: /approve/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /request revision/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /resume from checkpoint/i })).not.toBeInTheDocument();
  });

  it("disables Request Revision when revisionRound reaches maxRevisionRounds and shows Resume on PAUSED_INFRA_ERROR", async () => {
    const user = userEvent.setup();
    const onDecision = vi.fn();

    const { rerender } = render(
      <ReviewPanel
        status="AWAITING_APPROVAL"
        revisionRound={3}
        maxRevisionRounds={3}
        diff={sampleDiff}
        diagnosis="Needs boundary check."
        verificationOutput={sampleVerification}
        onDecision={onDecision}
      />
    );

    const reviseButton = screen.getByRole("button", { name: /request revision/i });
    expect(reviseButton).toBeDisabled();

    rerender(
      <ReviewPanel
        status="PAUSED_INFRA_ERROR"
        revisionRound={1}
        maxRevisionRounds={3}
        diff=""
        diagnosis="Ollama connection refused during coder_agent."
        verificationOutput={null}
        onDecision={onDecision}
      />
    );

    expect(screen.queryByRole("button", { name: /approve/i })).not.toBeInTheDocument();
    const resumeButton = screen.getByRole("button", { name: /resume from checkpoint/i });
    expect(resumeButton).toBeEnabled();
    expect(screen.getByRole("button", { name: /reject/i })).toBeEnabled();

    await user.click(resumeButton);
    expect(onDecision).toHaveBeenCalledWith({
      action: "RETRY_FROM_CHECKPOINT",
    });
  });

  it("renders failure classification badges in PipelineTimeline", () => {
    const events: TraceEvent[] = [
      {
        node: "triage_agent",
        event_type: "triage_completed",
        message: "Identified failing test test_divide_by_zero",
        timestamp: "2026-12-06T12:00:01Z",
        latency_ms: 420,
        tokens_delta: 310,
      },
      {
        node: "planner_agent",
        event_type: "SCHEMA_RETRY",
        message: "Malformed JSON output, retrying schema validation",
        timestamp: "2026-12-06T12:00:02Z",
        latency_ms: 580,
        tokens_delta: 240,
      },
      {
        node: "patch_and_verify",
        event_type: "PATCH_GUARD_REJECTED",
        message: "Protected test file edit blocked by PatchGuard",
        timestamp: "2026-12-06T12:00:03Z",
        latency_ms: 45,
        tokens_delta: 0,
      },
      {
        node: "coder_agent",
        event_type: "LOOP_DETECTED",
        message: "Duplicate patch hash detected on attempt 2",
        timestamp: "2026-12-06T12:00:04Z",
        latency_ms: 610,
        tokens_delta: 450,
      },
      {
        node: "recovery_router",
        event_type: "PAUSED_INFRA_ERROR",
        message: "Docker daemon unavailable",
        timestamp: "2026-12-06T12:00:05Z",
        latency_ms: 15,
        tokens_delta: 0,
      },
      {
        node: "patch_and_verify",
        event_type: "SANDBOX_TIMEOUT",
        message: "Sandbox execution exceeded 30s timeout",
        timestamp: "2026-12-06T12:00:06Z",
        latency_ms: 30000,
        tokens_delta: 0,
      },
    ];

    render(<PipelineTimeline status="PAUSED_INFRA_ERROR" events={events} />);

    // 5-stage state machine bar labels
    for (const stage of ["Triage", "Planner", "Coder", "Verifier", "Human Gate"]) {
      expect(screen.getByText(stage)).toBeInTheDocument();
    }

    // Failure classification badges
    expect(screen.getByText("SCHEMA_RETRY")).toBeInTheDocument();
    expect(screen.getByText("PATCH_GUARD_REJECTED")).toBeInTheDocument();
    expect(screen.getByText("LOOP_DETECTED")).toBeInTheDocument();
    expect(screen.getByText("PAUSED_INFRA_ERROR")).toBeInTheDocument();
    expect(screen.getByText("SANDBOX_TIMEOUT")).toBeInTheDocument();

    // Cumulative token usage (310 + 240 + 450 = 1000) and latency display
    expect(screen.getByText(/1,000|1000/)).toBeInTheDocument();
    expect(screen.getAllByText(/420\s*ms/i).length).toBeGreaterThanOrEqual(1);
  });

  it("renders health footer in Sidebar and submits a new run from NewRunModal", async () => {
    const user = userEvent.setup();
    const onCreateRun = vi.fn().mockResolvedValue(true);
    const onSelectRun = vi.fn();
    const onOpenNewRun = vi.fn();
    const onClose = vi.fn();

    const health: HealthResponse = {
      ollama: { ok: true, detail: "Connected to qwen2.5-coder:7b" },
      docker: { ok: true, detail: "Docker Engine ready" },
      postgres: { ok: false, detail: "Connection refused" },
    };

    const benchmarks: BenchmarkCase[] = [
      {
        case_id: "bug-01-off-by-one",
        title: "Off-by-one slice in pagination",
        repo_path: "/repos/pagination-demo",
        bug_report: "Page 2 skips the first item in paginate()",
        test_command: "pytest -q",
      },
    ];

    const runs: RunRecord[] = [
      {
        run_id: "run-abc123",
        thread_id: "run-abc123",
        status: "AWAITING_APPROVAL",
        config: {
          repo_path: "/repos/sample",
          bug_report: "Crash on empty list",
          test_command: "pytest -q",
          allow_test_edits: false,
          sandbox_image: "multigents-sandbox:latest",
          budget: {
            max_repair_attempts: 3,
            max_schema_retries: 2,
            max_infra_retries: 3,
            max_revision_rounds: 3,
            max_total_tokens: 40000,
            sandbox_timeout_sec: 30,
          },
        },
        model: "qwen2.5-coder:7b",
        created_at: "2026-12-06T12:00:00Z",
        updated_at: "2026-12-06T12:01:00Z",
        current_diff: sampleDiff,
        repair_attempt: 1,
        revision_round: 0,
        tokens_used: 850,
        attempt_history: [],
        duration_ms: 1200,
      },
    ];

    render(
      <>
        <Sidebar
          health={health}
          runs={runs}
          selectedRunId="run-abc123"
          onSelectRun={onSelectRun}
          onOpenNewRun={onOpenNewRun}
        />
        <NewRunModal
          isOpen={true}
          benchmarks={benchmarks}
          isSubmitting={false}
          onClose={onClose}
          onCreateRun={onCreateRun}
        />
      </>
    );

    const healthRegion = screen.getByLabelText(/system health/i);
    expect(within(healthRegion).getByText("Ollama")).toBeInTheDocument();
    expect(within(healthRegion).getByText("Docker")).toBeInTheDocument();
    expect(within(healthRegion).getByText("Postgres")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /new run/i }));
    expect(onOpenNewRun).toHaveBeenCalledTimes(1);

    const repoInput = screen.getByLabelText(/repository path/i);
    const bugInput = screen.getByLabelText(/bug report/i);
    const allowTestEdits = screen.getByLabelText(/allow test edits/i);

    await user.clear(repoInput);
    await user.type(repoInput, "C:\\repos\\my-service");
    await user.clear(bugInput);
    await user.type(bugInput, "ZeroDivisionError when denominator is 0");
    await user.click(allowTestEdits);

    await user.click(screen.getByRole("button", { name: /launch run/i }));

    await waitFor(() => {
      expect(onCreateRun).toHaveBeenCalledTimes(1);
    });

    expect(onCreateRun).toHaveBeenCalledWith(
      expect.objectContaining({
        repo_path: "C:\\repos\\my-service",
        bug_report: "ZeroDivisionError when denominator is 0",
        allow_test_edits: true,
      })
    );
    expect(onClose).toHaveBeenCalledTimes(1);

    expect(App).toBeDefined();
  });

  it("loads runs and streams SSE trace events into the dashboard", async () => {
    const runDetail = {
      run_id: "run-live-1",
      thread_id: "run-live-1",
      status: "RUNNING",
      config: {
        repo_path: "/repos/demo",
        bug_report: "Division by zero crash",
        test_command: "pytest -q",
        allow_test_edits: false,
        sandbox_image: "multigents-sandbox:latest",
        budget: {
          max_repair_attempts: 3,
          max_schema_retries: 2,
          max_infra_retries: 3,
          max_revision_rounds: 3,
          max_total_tokens: 40000,
          sandbox_timeout_sec: 30,
        },
      },
      model: "qwen2.5-coder:7b",
      created_at: "2026-12-06T12:00:00Z",
      updated_at: "2026-12-06T12:00:10Z",
      plan: {
        root_cause: "Missing guard for b == 0",
        allowed_files: ["src/calculator.py"],
        strategy: "Raise ValueError when denominator is zero",
        risk_level: "low",
      },
      current_diff: sampleDiff,
      verification_result: sampleVerification,
      repair_attempt: 1,
      revision_round: 0,
      tokens_used: 520,
      attempt_history: [],
      duration_ms: 950,
      events: [
        {
          node: "triage_agent",
          event_type: "triage_completed",
          message: "Triaged division failure",
          timestamp: "2026-12-06T12:00:02Z",
          latency_ms: 210,
          tokens_delta: 200,
        },
      ],
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/health")) {
        return new Response(
          JSON.stringify({
            postgres: { ok: true, detail: "ok" },
            docker: { ok: true, detail: "ok" },
            ollama: { ok: true, detail: "ok" },
          }),
          { status: 200 }
        );
      }
      if (url.endsWith("/api/benchmarks")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/api/runs?")) {
        return new Response(JSON.stringify([runDetail]), { status: 200 });
      }
      if (url.endsWith("/api/runs/run-live-1")) {
        return new Response(JSON.stringify(runDetail), { status: 200 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    vi.stubGlobal("fetch", fetchMock);

    let lastSource: { onmessage: ((ev: MessageEvent) => void) | null; close: () => void } | null =
      null;
    class MockEventSource {
      onmessage: ((ev: MessageEvent) => void) | null = null;
      onerror: ((ev: Event) => void) | null = null;
      close = vi.fn();
      constructor(_url: string) {
        lastSource = this;
      }
    }
    vi.stubGlobal("EventSource", MockEventSource);

    const user = userEvent.setup();
    render(<App />);

    // RUNNING runs auto-select the Live Trace tab.
    expect(await screen.findByText("Triaged division failure")).toBeInTheDocument();

    expect(lastSource).not.toBeNull();
    act(() => {
      lastSource!.onmessage?.({
        data: JSON.stringify({
          node: "patch_and_verify",
          event_type: "verification_passed",
          message: "Pytest and ruff succeeded",
          timestamp: "2026-12-06T12:00:08Z",
          latency_ms: 140,
          tokens_delta: 0,
        }),
      } as MessageEvent);
    });

    expect(await screen.findByText("Pytest and ruff succeeded")).toBeInTheDocument();

    // Switching to Review & Diff shows diagnosis, diff line kinds, and Pytest/Ruff tabs.
    await user.click(screen.getByRole("tab", { name: /review & diff/i }));
    expect(await screen.findByText(/Missing guard for b == 0/)).toBeInTheDocument();
    expect(screen.getByText("+ if b == 0:")).toHaveAttribute("data-diff-kind", "add");
    expect(screen.getByText("- return a / b")).toHaveAttribute("data-diff-kind", "remove");
    await user.click(screen.getByRole("button", { name: /^ruff$/i }));
    expect(screen.getByText("All checks passed!")).toBeInTheDocument();

    vi.unstubAllGlobals();
  });

  it("formats FastAPI 422 array detail errors without [object Object]", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          detail: [
            {
              loc: ["body", "test_command"],
              msg: "Value error, test_command must start with 'pytest'",
              type: "value_error",
            },
          ],
        }),
        { status: 422, headers: { "Content-Type": "application/json" } }
      )
    );
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      createRun({
        repo_path: "/repos/demo",
        bug_report: "Broken test",
        test_command: "rm -rf /",
        allow_test_edits: false,
        sandbox_image: "multigents-sandbox:latest",
        budget: {
          max_repair_attempts: 3,
          max_schema_retries: 2,
          max_infra_retries: 3,
          max_revision_rounds: 3,
          max_total_tokens: 40000,
          sandbox_timeout_sec: 30,
        },
      })
    ).rejects.toThrow(/body\.test_command: Value error, test_command must start with 'pytest'/);

    vi.unstubAllGlobals();
  });

  it("clears feedback after REVISE and resets ReviewPanel form state across run switches", async () => {
    const user = userEvent.setup();
    const onDecision = vi.fn().mockResolvedValue(undefined);

    const { unmount } = render(
      <ReviewPanel
        status="AWAITING_APPROVAL"
        revisionRound={0}
        maxRevisionRounds={3}
        diff={sampleDiff}
        diagnosis="Needs edge case check."
        verificationOutput={sampleVerification}
        onDecision={onDecision}
        createBranchOption={true}
      />
    );

    const feedbackBox = screen.getByLabelText(/operator feedback/i);
    await user.type(feedbackBox, "Also handle negative infinity");
    await user.click(screen.getByRole("button", { name: /request revision/i }));

    expect(onDecision).toHaveBeenCalledWith({
      action: "REVISE",
      feedback: "Also handle negative infinity",
    });
    expect(feedbackBox).toHaveValue("");
    unmount();

    const makeRun = (runId: string) => ({
      run_id: runId,
      thread_id: runId,
      status: "AWAITING_APPROVAL" as const,
      config: {
        repo_path: `/repos/${runId}`,
        bug_report: `Bug in ${runId}`,
        test_command: "pytest -q",
        allow_test_edits: false,
        sandbox_image: "multigents-sandbox:latest",
        budget: {
          max_repair_attempts: 3,
          max_schema_retries: 2,
          max_infra_retries: 3,
          max_revision_rounds: 3,
          max_total_tokens: 40000,
          sandbox_timeout_sec: 30,
        },
      },
      model: "qwen2.5-coder:7b",
      created_at: "2026-12-06T12:00:00Z",
      updated_at: "2026-12-06T12:00:05Z",
      current_diff: sampleDiff,
      verification_result: sampleVerification,
      repair_attempt: 1,
      revision_round: 0,
      tokens_used: 100,
      attempt_history: [],
      duration_ms: 500,
      events: [],
    });

    const runOne = makeRun("run-one");
    const runTwo = makeRun("run-two");

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/health")) {
          return new Response(
            JSON.stringify({
              postgres: { ok: true, detail: "ok" },
              docker: { ok: true, detail: "ok" },
              ollama: { ok: true, detail: "ok" },
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/benchmarks")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.includes("/api/runs?")) {
          return new Response(JSON.stringify([runOne, runTwo]), { status: 200 });
        }
        if (url.endsWith("/api/runs/run-one")) {
          return new Response(JSON.stringify(runOne), { status: 200 });
        }
        if (url.endsWith("/api/runs/run-two")) {
          return new Response(JSON.stringify(runTwo), { status: 200 });
        }
        return new Response(JSON.stringify({}), { status: 200 });
      })
    );

    vi.stubGlobal(
      "EventSource",
      class {
        onmessage = null;
        onerror = null;
        close = vi.fn();
      }
    );

    render(<App />);

    const appBranchCheckbox = await screen.findByRole("checkbox", {
      name: /create local branch/i,
    });
    const appFeedback = screen.getByLabelText(/operator feedback/i);

    await user.click(appBranchCheckbox);
    await user.type(appFeedback, "Draft note for run one");
    expect(appBranchCheckbox).toBeChecked();

    await user.click(screen.getByRole("button", { name: /run-two/i }));

    await waitFor(() => {
      expect(screen.getByRole("checkbox", { name: /create local branch/i })).not.toBeChecked();
      expect(screen.getByLabelText(/operator feedback/i)).toHaveValue("");
    });

    vi.unstubAllGlobals();
  });

  it("renders lowercase backend events and node_exit completed styling in PipelineTimeline", () => {
    const events: TraceEvent[] = [
      {
        node: "prepare_workspace",
        event_type: "node_exit",
        message: "Workspace staged",
        timestamp: "2026-12-06T12:00:01Z",
        latency_ms: 40,
        tokens_delta: 0,
      },
      {
        node: "triage_agent",
        event_type: "node_exit",
        message: "Triage completed",
        timestamp: "2026-12-06T12:00:02Z",
        latency_ms: 120,
        tokens_delta: 150,
      },
      {
        node: "planner_agent",
        event_type: "schema_retry",
        message: "Retrying malformed FixPlan JSON",
        timestamp: "2026-12-06T12:00:03Z",
        latency_ms: 90,
        tokens_delta: 100,
      },
      {
        node: "patch_and_verify",
        event_type: "patch_rejected",
        message: "Patch guard rejected out-of-scope edit",
        timestamp: "2026-12-06T12:00:04Z",
        latency_ms: 20,
        tokens_delta: 0,
      },
      {
        node: "patch_and_verify",
        event_type: "verification_failed",
        message: "Pytest failed on test_add",
        timestamp: "2026-12-06T12:00:05Z",
        latency_ms: 85,
        tokens_delta: 0,
      },
      {
        node: "coder_agent",
        event_type: "infra_retry",
        message: "Retrying Ollama request",
        timestamp: "2026-12-06T12:00:06Z",
        latency_ms: 30,
        tokens_delta: 0,
      },
      {
        node: "patch_and_verify",
        event_type: "sandbox_timeout",
        message: "Sandbox timed out",
        timestamp: "2026-12-06T12:00:07Z",
        latency_ms: 30000,
        tokens_delta: 0,
      },
      {
        node: "triage_agent",
        event_type: "unreproducible",
        message: "Bug did not reproduce",
        timestamp: "2026-12-06T12:00:08Z",
        latency_ms: 50,
        tokens_delta: 0,
      },
      {
        node: "coder_agent",
        event_type: "node_error",
        message: "Unhandled node failure",
        timestamp: "2026-12-06T12:00:09Z",
        latency_ms: 15,
        tokens_delta: 0,
      },
      {
        node: "recovery_router",
        event_type: "pause_infra",
        message: "Paused on infra failure",
        timestamp: "2026-12-06T12:00:10Z",
        latency_ms: 10,
        tokens_delta: 0,
      },
      {
        node: "recovery_router",
        event_type: "escalate",
        message: "Escalated to human",
        timestamp: "2026-12-06T12:00:11Z",
        latency_ms: 10,
        tokens_delta: 0,
      },
      {
        node: "recovery_router",
        event_type: "retry_coder",
        message: "Retrying coder",
        timestamp: "2026-12-06T12:00:12Z",
        latency_ms: 10,
        tokens_delta: 0,
      },
    ];

    const { rerender } = render(<PipelineTimeline status="RUNNING" events={events} />);

    const schemaBadge = screen.getByText("schema_retry");
    expect(schemaBadge).toHaveAttribute("data-event-tone", "warning");

    const patchRejectedBadge = screen.getByText("patch_rejected");
    expect(patchRejectedBadge).toHaveAttribute("data-event-tone", "warning");

    const verFailedBadge = screen.getByText("verification_failed");
    expect(verFailedBadge).toHaveAttribute("data-event-tone", "error");

    expect(screen.getByText("infra_retry")).toHaveAttribute("data-event-tone", "infra");
    expect(screen.getByText("sandbox_timeout")).toHaveAttribute("data-event-tone", "error");
    expect(screen.getByText("unreproducible")).toHaveAttribute("data-event-tone", "neutral");
    expect(screen.getByText("node_error")).toHaveAttribute("data-event-tone", "error");
    expect(screen.getByText("pause_infra")).toHaveAttribute("data-event-tone", "infra");
    expect(screen.getByText("escalate")).toHaveAttribute("data-event-tone", "warning");
    expect(screen.getByText("retry_coder")).toHaveAttribute("data-event-tone", "warning");

    const nodeExitBadges = screen.getAllByText("node_exit");
    expect(nodeExitBadges).toHaveLength(2);
    for (const badge of nodeExitBadges) {
      expect(badge).toHaveAttribute("data-event-tone", "success");
    }

    // When the latest event is a terminal node_exit for Triage while RUNNING, Triage is completed.
    rerender(<PipelineTimeline status="RUNNING" events={events.slice(0, 2)} />);
    const triageCard = screen.getByText("Triage").closest("[data-stage-state]");
    expect(triageCard).toHaveAttribute("data-stage-state", "completed");
  });

  it("populates repoPath and bugReport when selecting a benchmark in NewRunModal", async () => {
    const user = userEvent.setup();
    const onCreateRun = vi.fn().mockResolvedValue(true);
    const benchmarks: BenchmarkCase[] = [
      {
        case_id: "case_01",
        title: "Pagination slice off-by-one",
        bug_report: "paginate(items, page=1, page_size=3) skips page 1",
      },
    ];

    render(
      <NewRunModal
        isOpen={true}
        benchmarks={benchmarks}
        isSubmitting={false}
        onClose={vi.fn()}
        onCreateRun={onCreateRun}
      />
    );

    const launchBtn = screen.getByRole("button", { name: /launch run/i });
    expect(launchBtn).toBeDisabled();

    await user.selectOptions(screen.getByLabelText(/benchmark case/i), "case_01");

    expect(screen.getByLabelText(/repository path/i)).toHaveValue("benchmark:case_01");
    expect(screen.getByLabelText(/bug report/i)).toHaveValue(
      "paginate(items, page=1, page_size=3) skips page 1"
    );
    expect(launchBtn).toBeEnabled();

    await user.click(launchBtn);
    await waitFor(() => {
      expect(onCreateRun).toHaveBeenCalledWith(
        expect.objectContaining({
          repo_path: "benchmark:case_01",
          bug_report: "paginate(items, page=1, page_size=3) skips page 1",
        })
      );
    });
  });

  it("skips EventSource for non-live runs, closes on stream_end, and avoids redundant getRunDetail calls", async () => {
    const nonLiveRun = {
      run_id: "run-paused-1",
      thread_id: "run-paused-1",
      status: "AWAITING_APPROVAL" as const,
      config: {
        repo_path: "/repos/paused",
        bug_report: "Paused run",
        test_command: "pytest -q",
        allow_test_edits: false,
        sandbox_image: "multigents-sandbox:latest",
        budget: {
          max_repair_attempts: 3,
          max_schema_retries: 2,
          max_infra_retries: 3,
          max_revision_rounds: 3,
          max_total_tokens: 40000,
          sandbox_timeout_sec: 30,
        },
      },
      model: "qwen2.5-coder:7b",
      created_at: "2026-12-06T12:00:00Z",
      updated_at: "2026-12-06T12:00:10Z",
      plan: {
        root_cause: "Paused diagnosis",
        allowed_files: ["app.py"],
        strategy: "Fix",
        risk_level: "low" as const,
      },
      current_diff: sampleDiff,
      verification_result: sampleVerification,
      repair_attempt: 1,
      revision_round: 0,
      tokens_used: 100,
      attempt_history: [],
      duration_ms: 500,
      events: [],
    };

    const liveRun = {
      ...nonLiveRun,
      run_id: "run-active-2",
      thread_id: "run-active-2",
      status: "RUNNING" as const,
      config: {
        ...nonLiveRun.config,
        repo_path: "/repos/run-active-2",
        bug_report: "Active run",
      },
      plan: {
        root_cause: "Active diagnosis",
        allowed_files: ["app.py"],
        strategy: "Fix",
        risk_level: "low" as const,
      },
    };

    const detailCalls: string[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/health")) {
        return new Response(
          JSON.stringify({
            postgres: { ok: true, detail: "ok" },
            docker: { ok: true, detail: "ok" },
            ollama: { ok: true, detail: "ok" },
          }),
          { status: 200 }
        );
      }
      if (url.endsWith("/api/benchmarks")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/api/runs?")) {
        return new Response(JSON.stringify([nonLiveRun, liveRun]), { status: 200 });
      }
      if (url.endsWith("/api/runs/run-paused-1")) {
        detailCalls.push("run-paused-1");
        return new Response(JSON.stringify(nonLiveRun), { status: 200 });
      }
      if (url.endsWith("/api/runs/run-active-2")) {
        detailCalls.push("run-active-2");
        return new Response(JSON.stringify(liveRun), { status: 200 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const createdSources: Array<{
      url: string;
      onmessage: ((ev: MessageEvent) => void) | null;
      listeners: Record<string, Array<(ev: Event) => void>>;
      close: ReturnType<typeof vi.fn>;
    }> = [];

    class TrackingEventSource {
      url: string;
      onmessage: ((ev: MessageEvent) => void) | null = null;
      onerror: ((ev: Event) => void) | null = null;
      listeners: Record<string, Array<(ev: Event) => void>> = {};
      close = vi.fn();
      constructor(url: string) {
        this.url = url;
        createdSources.push(this);
      }
      addEventListener(type: string, listener: (ev: Event) => void) {
        this.listeners[type] = this.listeners[type] ?? [];
        this.listeners[type].push(listener);
      }
    }
    vi.stubGlobal("EventSource", TrackingEventSource);

    const user = userEvent.setup();
    render(<App />);

    expect(await screen.findByText(/Paused diagnosis/)).toBeInTheDocument();
    expect(createdSources).toHaveLength(0);

    await user.click(screen.getByRole("button", { name: /run-active-2/i }));
    await waitFor(() => {
      expect(createdSources).toHaveLength(1);
    });
    expect(createdSources[0].url).toContain("/api/runs/run-active-2/stream");

    const callsBeforeBurst = detailCalls.filter((id) => id === "run-active-2").length;

    act(() => {
      for (const evType of ["schema_retry", "infra_retry", "retry_coder"]) {
        createdSources[0].onmessage?.({
          data: JSON.stringify({
            node: "coder_agent",
            event_type: evType,
            message: `Event ${evType}`,
            timestamp: "2026-12-06T12:00:05Z",
            latency_ms: 10,
            tokens_delta: 0,
          }),
        } as MessageEvent);
      }
    });

    expect(screen.getByText("Event schema_retry")).toBeInTheDocument();
    expect(detailCalls.filter((id) => id === "run-active-2").length).toBe(callsBeforeBurst);

    // A burst of 3 replayed node_exit events must be coalesced instead of issuing 3 requests.
    act(() => {
      for (const node of ["prepare_workspace", "triage_agent", "planner_agent"]) {
        createdSources[0].onmessage?.({
          data: JSON.stringify({
            node,
            event_type: "node_exit",
            message: `Finished ${node}`,
            timestamp: "2026-12-06T12:00:06Z",
            latency_ms: 20,
            tokens_delta: 50,
          }),
        } as MessageEvent);
      }
    });

    await waitFor(() => {
      expect(detailCalls.filter((id) => id === "run-active-2").length).toBe(callsBeforeBurst + 1);
    });

    const callsAfterTransitionBurst = detailCalls.filter((id) => id === "run-active-2").length;

    act(() => {
      for (const cb of createdSources[0].listeners.stream_end ?? []) {
        cb(new Event("stream_end"));
      }
    });

    expect(createdSources[0].close).toHaveBeenCalledTimes(1);
    await waitFor(() => {
      expect(detailCalls.filter((id) => id === "run-active-2").length).toBe(
        callsAfterTransitionBurst + 1
      );
    });

    vi.unstubAllGlobals();
  });

  it("ignores stale getRunDetail responses when switching runs rapidly", async () => {
    const makeRun = (runId: string, rootCause: string) => ({
      run_id: runId,
      thread_id: runId,
      status: "AWAITING_APPROVAL" as const,
      config: {
        repo_path: `/repos/${runId}`,
        bug_report: `Bug in ${runId}`,
        test_command: "pytest -q",
        allow_test_edits: false,
        sandbox_image: "multigents-sandbox:latest",
        budget: {
          max_repair_attempts: 3,
          max_schema_retries: 2,
          max_infra_retries: 3,
          max_revision_rounds: 3,
          max_total_tokens: 40000,
          sandbox_timeout_sec: 30,
        },
      },
      model: "qwen2.5-coder:7b",
      created_at: "2026-12-06T12:00:00Z",
      updated_at: "2026-12-06T12:00:05Z",
      plan: {
        root_cause: rootCause,
        allowed_files: ["app.py"],
        strategy: "Fix",
        risk_level: "low" as const,
      },
      current_diff: sampleDiff,
      verification_result: sampleVerification,
      repair_attempt: 1,
      revision_round: 0,
      tokens_used: 100,
      attempt_history: [],
      duration_ms: 500,
      events: [],
    });

    const slowRun = makeRun("run-slow", "Stale diagnosis from slow run");
    const fastRun = makeRun("run-fast", "Fresh diagnosis from fast run");

    let resolveSlow!: (res: Response) => void;
    const slowPromise = new Promise<Response>((resolve) => {
      resolveSlow = resolve;
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/health")) {
          return new Response(
            JSON.stringify({
              postgres: { ok: true, detail: "ok" },
              docker: { ok: true, detail: "ok" },
              ollama: { ok: true, detail: "ok" },
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/benchmarks")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.includes("/api/runs?")) {
          return new Response(JSON.stringify([slowRun, fastRun]), { status: 200 });
        }
        if (url.endsWith("/api/runs/run-slow")) {
          return slowPromise;
        }
        if (url.endsWith("/api/runs/run-fast")) {
          return new Response(JSON.stringify(fastRun), { status: 200 });
        }
        return new Response(JSON.stringify({}), { status: 200 });
      })
    );

    vi.stubGlobal(
      "EventSource",
      class {
        onmessage = null;
        onerror = null;
        close = vi.fn();
      }
    );

    const user = userEvent.setup();
    render(<App />);

    const fastButton = await screen.findByRole("button", { name: /run-fast/i });
    await user.click(fastButton);
    expect(await screen.findByText(/Fresh diagnosis from fast run/)).toBeInTheDocument();

    await act(async () => {
      resolveSlow(new Response(JSON.stringify(slowRun), { status: 200 }));
      await slowPromise;
    });

    expect(screen.getByText(/Fresh diagnosis from fast run/)).toBeInTheDocument();
    expect(screen.queryByText(/Stale diagnosis from slow run/)).not.toBeInTheDocument();

    vi.unstubAllGlobals();
  });
});
