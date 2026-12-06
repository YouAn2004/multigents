import "@testing-library/jest-dom";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { createRun } from "../api";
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

  it("renders health badges and submits a new run from Sidebar", async () => {
    const user = userEvent.setup();
    const onCreateRun = vi.fn().mockResolvedValue(undefined);
    const onSelectRun = vi.fn();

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
      <Sidebar
        health={health}
        benchmarks={benchmarks}
        runs={runs}
        selectedRunId="run-abc123"
        onSelectRun={onSelectRun}
        onCreateRun={onCreateRun}
        isSubmitting={false}
      />
    );

    const healthRegion = screen.getByLabelText(/system health/i);
    expect(within(healthRegion).getByText("Ollama")).toBeInTheDocument();
    expect(within(healthRegion).getByText("Docker")).toBeInTheDocument();
    expect(within(healthRegion).getByText("Postgres")).toBeInTheDocument();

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

    // Ensure App module is also imported cleanly
    expect(App).toBeDefined();
  });

  it("loads runs and streams SSE trace events into the dashboard", async () => {
    const runDetail = {
      run_id: "run-live-1",
      thread_id: "run-live-1",
      status: "AWAITING_APPROVAL",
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

    render(<App />);

    expect(await screen.findByText(/Missing guard for b == 0/)).toBeInTheDocument();
    expect(screen.getByText("Triaged division failure")).toBeInTheDocument();
    expect(screen.getByText("+ if b == 0:")).toHaveClass("text-emerald-300");
    expect(screen.getByText("- return a / b")).toHaveClass("text-rose-300");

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
});
