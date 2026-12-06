"""Automated 8-scenario fault-injection suite for the MultiGents failure-handling matrix."""

import subprocess
from pathlib import Path

import pytest
from conftest import FakeLLMClient, FakeSandboxRunner
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from multigents.graph import (
    GraphDeps,
    InvalidHumanActionError,
    build_graph,
    validate_human_action,
)
from multigents.llm import LLMInfraError, LLMResponse, LLMSchemaError
from multigents.sandbox import SandboxInfraError, SandboxResult
from multigents.schemas import (
    ErrorType,
    FixPlan,
    HumanAction,
    HumanActionType,
    PatchProposal,
    PipelineState,
    RunBudget,
    RunConfig,
    RunStatus,
    SearchReplaceEdit,
    TriageReport,
)
from multigents.workspace import capture_unified_diff


def _git_stdout(cwd: Path, *args: str) -> str:
    """Run a git command inside cwd and return stripped stdout."""
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout.strip()


def _initial_state(
    run_id: str,
    repo_path: Path,
    *,
    allow_test_edits: bool = False,
    budget: RunBudget | None = None,
) -> PipelineState:
    """Construct a clean initial PipelineState for fault-injection tests."""
    return {
        "run_id": run_id,
        "thread_id": f"thread-{run_id}",
        "config": RunConfig(
            repo_path=str(repo_path),
            bug_report="add(1, 2) returns -1 instead of 3",
            allow_test_edits=allow_test_edits,
            budget=budget or RunBudget(),
        ),
    }


def _triage_report() -> TriageReport:
    return TriageReport(
        failing_tests=["tests/test_app.py::test_add"],
        implicated_files=["app.py"],
        symptom_summary="add() returns a - b instead of a + b",
    )


def _fix_plan(allowed_files: list[str] | None = None) -> FixPlan:
    return FixPlan(
        root_cause="Wrong arithmetic operator in app.py add()",
        allowed_files=allowed_files or ["app.py"],
        strategy="Replace subtraction with addition",
        risk_level="low",
    )


def _good_patch() -> PatchProposal:
    return PatchProposal(
        summary="Fix add() to return a + b",
        edits=[
            SearchReplaceEdit(
                file_path="app.py",
                search_block="    return a - b",
                replace_block="    return a + b",
                rationale="Return sum of a and b",
            )
        ],
    )


def _bad_patch(expr: str, summary: str) -> PatchProposal:
    return PatchProposal(
        summary=summary,
        edits=[
            SearchReplaceEdit(
                file_path="app.py",
                search_block="    return a - b",
                replace_block=f"    return {expr}",
                rationale=summary,
            )
        ],
    )


def _assert_source_repo_untouched(repo: Path, head_before: str) -> None:
    """Assert the source Git repository HEAD, working tree and file contents are intact."""
    assert _git_stdout(repo, "rev-parse", "HEAD") == head_before
    assert _git_stdout(repo, "status", "--porcelain") == ""
    assert (repo / "app.py").read_text(encoding="utf-8") == "def add(a, b):\n    return a - b\n"


async def test_infra_outage_backoff_pause_and_resume_after_restart(
    make_sample_git_repo: Path,
    tmp_path: Path,
    fake_sandbox_fix_passes: FakeSandboxRunner,
) -> None:
    """Verify 3 exponential backoff retries, SQLite pause and restart resume at failed_node."""
    repo = make_sample_git_repo
    head_before = _git_stdout(repo, "rev-parse", "HEAD")
    db_path = tmp_path / "cp.db"
    runs_root = tmp_path / "runs"
    run_id = "fi-infra-restart"
    thread_cfg = {"configurable": {"thread_id": f"thread-{run_id}"}}
    recorded_sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        recorded_sleeps.append(seconds)

    llm_before_restart = FakeLLMClient(
        responses={
            "triage_agent": [_triage_report()],
            "planner_agent": [
                LLMInfraError("Ollama connection refused (attempt 1)"),
                LLMInfraError("Ollama connection refused (attempt 2)"),
                LLMInfraError("Ollama connection refused (attempt 3)"),
                LLMInfraError("Ollama connection refused (attempt 4)"),
            ],
        }
    )

    deps_before = GraphDeps(
        llm=llm_before_restart,
        sandbox=fake_sandbox_fix_passes,
        runs_root=runs_root,
        sleep_fn=fake_sleep,
    )
    async with AsyncSqliteSaver.from_conn_string(str(db_path)) as cp_before:
        graph_before = build_graph(deps_before, cp_before)
        paused = await graph_before.ainvoke(_initial_state(run_id, repo), config=thread_cfg)

    assert "__interrupt__" in paused
    assert isinstance(paused["status"], RunStatus)
    assert isinstance(paused["config"], RunConfig)
    assert paused["status"] == RunStatus.PAUSED_INFRA_ERROR
    assert paused["failed_node"] == "planner_agent"
    assert paused["last_error"] is not None
    assert paused["last_error"].error_type == ErrorType.INFRA_LLM_UNAVAILABLE
    assert paused["infra_retry_count"] == 3
    assert recorded_sleeps == [1.0, 2.0, 4.0]
    assert sum(1 for c in llm_before_restart.calls if c["node_name"] == "triage_agent") == 1
    assert sum(1 for c in llm_before_restart.calls if c["node_name"] == "planner_agent") == 4
    assert db_path.exists()

    # Simulate backend process restart: brand-new checkpointer handle and brand-new build_graph.
    # Omit triage_agent responses so any accidental upstream re-execution fails immediately.
    llm_after_restart = FakeLLMClient(
        responses={
            "planner_agent": [_fix_plan()],
            "coder_agent": [_good_patch()],
        }
    )
    deps_after = GraphDeps(
        llm=llm_after_restart,
        sandbox=fake_sandbox_fix_passes,
        runs_root=runs_root,
        sleep_fn=fake_sleep,
    )
    async with AsyncSqliteSaver.from_conn_string(str(db_path)) as cp_after:
        graph_after = build_graph(deps_after, cp_after)
        resumed = await graph_after.ainvoke(
            Command(resume=HumanAction(action=HumanActionType.RETRY_FROM_CHECKPOINT)),
            config=thread_cfg,
        )

    assert "__interrupt__" in resumed
    assert resumed["status"] == RunStatus.AWAITING_APPROVAL
    assert resumed["failed_node"] is None
    assert resumed["last_error"] is None
    assert resumed["infra_retry_count"] == 0
    assert resumed["verification_result"] is not None
    assert resumed["verification_result"].passed is True
    assert "+    return a + b" in resumed["current_diff"]
    assert recorded_sleeps == [1.0, 2.0, 4.0]

    total_triage_calls = sum(
        1 for c in (*llm_before_restart.calls, *llm_after_restart.calls)
        if c["node_name"] == "triage_agent"
    )
    assert total_triage_calls == 1
    assert sum(1 for c in llm_after_restart.calls if c["node_name"] == "triage_agent") == 0
    assert sum(1 for c in llm_after_restart.calls if c["node_name"] == "planner_agent") == 1
    assert sum(1 for c in llm_after_restart.calls if c["node_name"] == "coder_agent") == 1
    assert sum(1 for call in fake_sandbox_fix_passes.pytest_calls if call["read_only"]) == 1
    _assert_source_repo_untouched(repo, head_before)


async def test_schema_violation_self_corrects_within_budget_and_escalates_beyond(
    make_sample_git_repo: Path,
    tmp_path: Path,
    fake_sandbox_fix_passes: FakeSandboxRunner,
) -> None:
    """Verify schema errors self-correct within budget and escalate with raw payload beyond."""
    repo = make_sample_git_repo
    head_before = _git_stdout(repo, "rev-parse", "HEAD")

    # Sub-case A: 2 schema violations self-corrected on 3rd attempt -> AWAITING_APPROVAL.
    llm_a = FakeLLMClient(
        responses={
            "triage_agent": [_triage_report()],
            "planner_agent": [_fix_plan()],
            "coder_agent": [
                LLMSchemaError(
                    raw_text="not valid json at all",
                    validation_error="Invalid JSON syntax",
                ),
                LLMSchemaError(
                    raw_text='{"summary": "partial"}',
                    validation_error="Field required: edits",
                ),
                _good_patch(),
            ],
        }
    )
    deps_a = GraphDeps(
        llm=llm_a,
        sandbox=fake_sandbox_fix_passes,
        runs_root=tmp_path / "runs_a",
    )
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp_a.db")) as cp_a:
        graph_a = build_graph(deps_a, cp_a)
        res_a = await graph_a.ainvoke(
            _initial_state("fi-schema-ok", repo),
            config={"configurable": {"thread_id": "thread-fi-schema-ok"}},
        )

    assert "__interrupt__" in res_a
    assert res_a["status"] == RunStatus.AWAITING_APPROVAL
    assert res_a["schema_retry_count"] == 2
    coder_calls_a = [c for c in llm_a.calls if c["node_name"] == "coder_agent"]
    assert len(coder_calls_a) == 3
    assert "not valid json at all" in coder_calls_a[1]["user_prompt"]
    assert "Field required: edits" in coder_calls_a[2]["user_prompt"]

    # Sub-case B: 3 consecutive schema violations exceed max_schema_retries=2 -> ESCALATED_HUMAN.
    raw_final = '{"summary": "still broken", "edits": "not-a-list"}'
    llm_b = FakeLLMClient(
        responses={
            "triage_agent": [_triage_report()],
            "planner_agent": [_fix_plan()],
            "coder_agent": [
                LLMSchemaError(raw_text="bad payload 1", validation_error="err 1"),
                LLMSchemaError(raw_text="bad payload 2", validation_error="err 2"),
                LLMSchemaError(raw_text=raw_final, validation_error="Input should be a valid list"),
            ],
        }
    )
    deps_b = GraphDeps(
        llm=llm_b,
        sandbox=fake_sandbox_fix_passes,
        runs_root=tmp_path / "runs_b",
    )
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp_b.db")) as cp_b:
        graph_b = build_graph(deps_b, cp_b)
        res_b = await graph_b.ainvoke(
            _initial_state("fi-schema-fail", repo),
            config={"configurable": {"thread_id": "thread-fi-schema-fail"}},
        )

    assert "__interrupt__" in res_b
    assert res_b["status"] == RunStatus.ESCALATED_HUMAN
    assert res_b["schema_retry_count"] == 2
    assert res_b["failed_node"] == "coder_agent"
    assert res_b["last_error"] is not None
    assert res_b["last_error"].error_type == ErrorType.SCHEMA_VIOLATION
    assert res_b["last_error"].details.get("raw_text") == raw_final
    assert sum(1 for c in llm_b.calls if c["node_name"] == "coder_agent") == 3
    _assert_source_repo_untouched(repo, head_before)


async def test_unreproducible_bug_short_circuits_triage(
    make_sample_git_repo: Path,
    tmp_path: Path,
) -> None:
    """Verify baseline passing pytest short-circuits to UNREPRODUCIBLE with zero LLM calls."""
    repo = make_sample_git_repo
    head_before = _git_stdout(repo, "rev-parse", "HEAD")

    llm = FakeLLMClient(responses={})
    sandbox = FakeSandboxRunner(
        pytest_results=[
            SandboxResult(exit_code=0, stdout="1 passed in 0.02s\n", stderr="", duration_ms=10)
        ]
    )
    deps = GraphDeps(llm=llm, sandbox=sandbox, runs_root=tmp_path / "runs")

    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.db")) as cp:
        graph = build_graph(deps, cp)
        result = await graph.ainvoke(
            _initial_state("fi-unrepro", repo),
            config={"configurable": {"thread_id": "thread-fi-unrepro"}},
        )

    assert "__interrupt__" not in result
    assert result["status"] == RunStatus.UNREPRODUCIBLE
    assert result["last_error"] is None
    assert llm.calls == []
    assert len(sandbox.pytest_calls) == 1
    assert sandbox.pytest_calls[0]["read_only"] is True
    assert sandbox.ruff_calls == []
    _assert_source_repo_untouched(repo, head_before)


async def test_patch_guard_violation_retries_then_escalates(
    make_sample_git_repo: Path,
    tmp_path: Path,
    fake_sandbox_fix_passes: FakeSandboxRunner,
) -> None:
    """Verify Patch Guard blocks test edits for 3 attempts, keeps workspace clean and escalates."""
    repo = make_sample_git_repo
    head_before = _git_stdout(repo, "rev-parse", "HEAD")
    forbidden_patch = PatchProposal(
        summary="Attempt to rewrite failing test",
        edits=[
            SearchReplaceEdit(
                file_path="tests/test_app.py",
                search_block="assert add(1, 2) == 3",
                replace_block="assert add(1, 2) == -1",
                rationale="Make assertion match buggy output",
            )
        ],
    )
    llm = FakeLLMClient(
        responses={
            "triage_agent": [_triage_report()],
            "planner_agent": [_fix_plan(["app.py", "tests/test_app.py"])],
            "coder_agent": [forbidden_patch],
        }
    )
    deps = GraphDeps(
        llm=llm,
        sandbox=fake_sandbox_fix_passes,
        runs_root=tmp_path / "runs",
    )

    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.db")) as cp:
        graph = build_graph(deps, cp)
        result = await graph.ainvoke(
            _initial_state("fi-patch-guard", repo, allow_test_edits=False),
            config={"configurable": {"thread_id": "thread-fi-patch-guard"}},
        )

    assert "__interrupt__" in result
    assert result["status"] == RunStatus.ESCALATED_HUMAN
    assert result["repair_attempt"] == 3
    assert result["last_error"] is not None
    assert result["last_error"].error_type == ErrorType.PATCH_GUARD_REJECTED
    assert len(result["attempt_history"]) == 3
    assert all(not rec.passed for rec in result["attempt_history"])
    assert sum(1 for c in llm.calls if c["node_name"] == "coder_agent") == 3
    coder_calls = [c for c in llm.calls if c["node_name"] == "coder_agent"]
    assert "PATCH_GUARD_REJECTED" in coder_calls[1]["user_prompt"]
    assert "PATCH_GUARD_REJECTED" in coder_calls[2]["user_prompt"]
    assert result["current_diff"] == ""
    assert sum(1 for ev in result["events"] if ev.event_type == "patch_rejected") == 3

    workspace_path = Path(result["workspace_path"])
    assert capture_unified_diff(workspace_path) == ""
    assert (workspace_path / "tests" / "test_app.py").read_text(encoding="utf-8") == (
        "from app import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"
    )
    assert fake_sandbox_fix_passes.ruff_calls == []
    assert len(fake_sandbox_fix_passes.pytest_calls) == 1
    _assert_source_repo_untouched(repo, head_before)


async def test_verification_failure_recovers_on_retry_and_escalates_on_exhaustion(
    make_sample_git_repo: Path,
    tmp_path: Path,
    fake_sandbox_fix_passes: FakeSandboxRunner,
) -> None:
    """Verify verification retry recovery and clean workspace rollback upon budget exhaustion."""
    repo = make_sample_git_repo
    head_before = _git_stdout(repo, "rev-parse", "HEAD")

    # Sub-case A: attempt 1 fails pytest, attempt 2 passes -> AWAITING_APPROVAL.
    llm_a = FakeLLMClient(
        responses={
            "triage_agent": [_triage_report()],
            "planner_agent": [_fix_plan()],
            "coder_agent": [
                _bad_patch("a * b", "Wrong multiplication operator"),
                _good_patch(),
            ],
        }
    )
    deps_a = GraphDeps(
        llm=llm_a,
        sandbox=fake_sandbox_fix_passes,
        runs_root=tmp_path / "runs_a",
    )
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp_a.db")) as cp_a:
        graph_a = build_graph(deps_a, cp_a)
        res_a = await graph_a.ainvoke(
            _initial_state("fi-verify-recover", repo),
            config={"configurable": {"thread_id": "thread-fi-verify-recover"}},
        )

    assert "__interrupt__" in res_a
    assert res_a["status"] == RunStatus.AWAITING_APPROVAL
    assert res_a["repair_attempt"] == 1
    assert len(res_a["attempt_history"]) == 2
    assert res_a["attempt_history"][0].passed is False
    assert res_a["attempt_history"][1].passed is True
    assert res_a["verification_result"] is not None
    assert res_a["verification_result"].passed is True
    assert "+    return a + b" in res_a["current_diff"]
    assert "a * b" not in res_a["current_diff"]
    assert capture_unified_diff(Path(res_a["workspace_path"])) == res_a["current_diff"]

    # Sub-case B: 3 consecutive pytest failures -> ESCALATED_HUMAN and clean workspace reset.
    llm_b = FakeLLMClient(
        responses={
            "triage_agent": [_triage_report()],
            "planner_agent": [_fix_plan()],
            "coder_agent": [
                _bad_patch("a * b", "Attempt 1 mul"),
                _bad_patch("a / b", "Attempt 2 div"),
                _bad_patch("a ** b", "Attempt 3 pow"),
            ],
        }
    )
    deps_b = GraphDeps(
        llm=llm_b,
        sandbox=fake_sandbox_fix_passes,
        runs_root=tmp_path / "runs_b",
    )
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp_b.db")) as cp_b:
        graph_b = build_graph(deps_b, cp_b)
        res_b = await graph_b.ainvoke(
            _initial_state("fi-verify-exhaust", repo),
            config={"configurable": {"thread_id": "thread-fi-verify-exhaust"}},
        )

    assert "__interrupt__" in res_b
    assert res_b["status"] == RunStatus.ESCALATED_HUMAN
    assert res_b["repair_attempt"] == 3
    assert res_b["last_error"] is not None
    assert res_b["last_error"].error_type == ErrorType.VERIFICATION_FAILED
    assert len(res_b["attempt_history"]) == 3
    assert all(not rec.passed for rec in res_b["attempt_history"])
    ws_b = Path(res_b["workspace_path"])
    assert capture_unified_diff(ws_b) == ""
    assert (ws_b / "app.py").read_text(encoding="utf-8") == "def add(a, b):\n    return a - b\n"
    _assert_source_repo_untouched(repo, head_before)


async def test_duplicate_patch_hash_and_token_budget_halt_immediately(
    make_sample_git_repo: Path,
    tmp_path: Path,
    fake_sandbox_fix_passes: FakeSandboxRunner,
) -> None:
    """Verify duplicate patch loops and token ceiling breaches escalate immediately."""
    repo = make_sample_git_repo
    head_before = _git_stdout(repo, "rev-parse", "HEAD")

    # Sub-case A: repeating exact same failing patch on attempt 2 triggers DUPLICATE_PATCH_LOOP.
    repeated_patch = _bad_patch("a * b", "Repeated failing patch")
    llm_a = FakeLLMClient(
        responses={
            "triage_agent": [_triage_report()],
            "planner_agent": [_fix_plan()],
            "coder_agent": [repeated_patch, repeated_patch],
        }
    )
    deps_a = GraphDeps(
        llm=llm_a,
        sandbox=fake_sandbox_fix_passes,
        runs_root=tmp_path / "runs_dup",
    )
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp_dup.db")) as cp_a:
        graph_a = build_graph(deps_a, cp_a)
        res_a = await graph_a.ainvoke(
            _initial_state("fi-dup-hash", repo),
            config={"configurable": {"thread_id": "thread-fi-dup-hash"}},
        )

    assert "__interrupt__" in res_a
    assert res_a["status"] == RunStatus.ESCALATED_HUMAN
    assert res_a["last_error"] is not None
    assert res_a["last_error"].error_type == ErrorType.DUPLICATE_PATCH_LOOP
    assert res_a["repair_attempt"] == 1
    assert sum(1 for c in llm_a.calls if c["node_name"] == "coder_agent") == 2
    assert res_a["current_diff"] == ""
    assert capture_unified_diff(Path(res_a["workspace_path"])) == ""

    # Sub-case B: total_tokens=45000 exceeds max_total_tokens=40000 -> TOKEN_BUDGET_EXHAUSTED.
    llm_b = FakeLLMClient(
        responses={
            "triage_agent": [
                LLMResponse(
                    parsed=_triage_report(),
                    raw_text="{}",
                    prompt_tokens=20000,
                    completion_tokens=25000,
                    total_tokens=45000,
                )
            ],
            "planner_agent": [_fix_plan()],
            "coder_agent": [_good_patch()],
        }
    )
    deps_b = GraphDeps(
        llm=llm_b,
        sandbox=fake_sandbox_fix_passes,
        runs_root=tmp_path / "runs_tok",
    )
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp_tok.db")) as cp_b:
        graph_b = build_graph(deps_b, cp_b)
        res_b = await graph_b.ainvoke(
            _initial_state("fi-token-budget", repo),
            config={"configurable": {"thread_id": "thread-fi-token-budget"}},
        )

    assert "__interrupt__" in res_b
    assert res_b["status"] == RunStatus.ESCALATED_HUMAN
    assert res_b["tokens_used"] == 45000
    assert res_b["last_error"] is not None
    assert res_b["last_error"].error_type == ErrorType.TOKEN_BUDGET_EXHAUSTED
    assert [c["node_name"] for c in llm_b.calls] == ["triage_agent"]
    assert capture_unified_diff(Path(res_b["workspace_path"])) == ""
    _assert_source_repo_untouched(repo, head_before)


async def test_sandbox_timeout_and_docker_outage(
    make_sample_git_repo: Path,
    tmp_path: Path,
) -> None:
    """Verify sandbox timeout feedback/escalation and Docker outage pause/resume behaviour."""
    repo = make_sample_git_repo
    head_before = _git_stdout(repo, "rev-parse", "HEAD")

    # Sub-case A1: timeout on attempt 1 resets workspace, feeds timeout feedback, recovers on retry.
    sandbox_recover = FakeSandboxRunner(
        pytest_results=[
            SandboxResult(exit_code=1, stdout="FAILED test_add", stderr="", duration_ms=15),
            SandboxResult(
                exit_code=124,
                stdout="",
                stderr="pytest timed out after 30s",
                duration_ms=30000,
                timed_out=True,
            ),
            SandboxResult(exit_code=0, stdout="1 passed in 0.03s\n", stderr="", duration_ms=15),
        ]
    )
    llm_recover = FakeLLMClient(
        responses={
            "triage_agent": [_triage_report()],
            "planner_agent": [_fix_plan()],
            "coder_agent": [_bad_patch("a * b", "Timeout attempt"), _good_patch()],
        }
    )
    deps_recover = GraphDeps(
        llm=llm_recover,
        sandbox=sandbox_recover,
        runs_root=tmp_path / "runs_to_ok",
    )
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp_to_ok.db")) as cp_to_ok:
        graph_to_ok = build_graph(deps_recover, cp_to_ok)
        res_to_ok = await graph_to_ok.ainvoke(
            _initial_state("fi-timeout-recover", repo),
            config={"configurable": {"thread_id": "thread-fi-timeout-recover"}},
        )

    assert "__interrupt__" in res_to_ok
    assert res_to_ok["status"] == RunStatus.AWAITING_APPROVAL
    assert res_to_ok["repair_attempt"] == 1
    assert res_to_ok["attempt_history"][0].passed is False
    assert "timed out" in (res_to_ok["attempt_history"][0].error or "")
    coder_calls = [c for c in llm_recover.calls if c["node_name"] == "coder_agent"]
    assert len(coder_calls) == 2
    assert "SANDBOX_TIMEOUT" in coder_calls[1]["user_prompt"]
    assert "pytest timed out after 30s" in coder_calls[1]["user_prompt"]

    # Sub-case A2: 3 consecutive timeouts escalate to ESCALATED_HUMAN with clean workspace.
    timeout_res = SandboxResult(
        exit_code=124,
        stdout="",
        stderr="pytest timed out after 30s",
        duration_ms=30000,
        timed_out=True,
    )
    sandbox_exhaust = FakeSandboxRunner(
        pytest_results=[
            SandboxResult(exit_code=1, stdout="FAILED test_add", stderr="", duration_ms=15),
            timeout_res,
            timeout_res,
            timeout_res,
        ]
    )
    llm_exhaust = FakeLLMClient(
        responses={
            "triage_agent": [_triage_report()],
            "planner_agent": [_fix_plan()],
            "coder_agent": [
                _bad_patch("a * b", "Timeout 1"),
                _bad_patch("a / b", "Timeout 2"),
                _bad_patch("a ** b", "Timeout 3"),
            ],
        }
    )
    deps_exhaust = GraphDeps(
        llm=llm_exhaust,
        sandbox=sandbox_exhaust,
        runs_root=tmp_path / "runs_to_fail",
    )
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp_to_fail.db")) as cp_to_fail:
        graph_to_fail = build_graph(deps_exhaust, cp_to_fail)
        res_to_fail = await graph_to_fail.ainvoke(
            _initial_state("fi-timeout-exhaust", repo),
            config={"configurable": {"thread_id": "thread-fi-timeout-exhaust"}},
        )

    assert "__interrupt__" in res_to_fail
    assert res_to_fail["status"] == RunStatus.ESCALATED_HUMAN
    assert res_to_fail["repair_attempt"] == 3
    assert res_to_fail["last_error"] is not None
    assert res_to_fail["last_error"].error_type == ErrorType.SANDBOX_TIMEOUT
    assert capture_unified_diff(Path(res_to_fail["workspace_path"])) == ""

    # Sub-case B: SandboxInfraError pauses as PAUSED_INFRA_ERROR with INFRA_DOCKER_UNAVAILABLE
    # and failed_node recorded, resetting workspace cleanly and resuming on retry.
    sandbox_docker = FakeSandboxRunner(
        pytest_results=[
            SandboxResult(exit_code=1, stdout="FAILED test_add", stderr="", duration_ms=15),
            SandboxResult(exit_code=0, stdout="1 passed in 0.03s\n", stderr="", duration_ms=15),
        ],
        ruff_results=[
            SandboxInfraError("Docker daemon socket unavailable"),
            SandboxResult(exit_code=0, stdout="All checks passed!\n", stderr="", duration_ms=5),
        ],
    )
    llm_docker = FakeLLMClient(
        responses={
            "triage_agent": [_triage_report()],
            "planner_agent": [_fix_plan()],
            "coder_agent": [_good_patch()],
        }
    )
    deps_docker = GraphDeps(
        llm=llm_docker,
        sandbox=sandbox_docker,
        runs_root=tmp_path / "runs_docker",
    )
    docker_cfg = {"configurable": {"thread_id": "thread-fi-docker-outage"}}
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp_docker.db")) as cp_docker:
        graph_docker = build_graph(deps_docker, cp_docker)
        paused_docker = await graph_docker.ainvoke(
            _initial_state("fi-docker-outage", repo),
            config=docker_cfg,
        )

        assert "__interrupt__" in paused_docker
        assert paused_docker["status"] == RunStatus.PAUSED_INFRA_ERROR
        assert paused_docker["failed_node"] == "patch_and_verify"
        assert paused_docker["last_error"] is not None
        assert paused_docker["last_error"].error_type == ErrorType.INFRA_DOCKER_UNAVAILABLE
        assert paused_docker["current_diff"] == ""
        assert capture_unified_diff(Path(paused_docker["workspace_path"])) == ""

        resumed_docker = await graph_docker.ainvoke(
            Command(resume=HumanAction(action=HumanActionType.RETRY_FROM_CHECKPOINT)),
            config=docker_cfg,
        )

    assert "__interrupt__" in resumed_docker
    assert resumed_docker["status"] == RunStatus.AWAITING_APPROVAL
    assert resumed_docker["failed_node"] is None
    assert resumed_docker["last_error"] is None
    assert sum(1 for c in llm_docker.calls if c["node_name"] == "coder_agent") == 1

    # Sub-case B2: SandboxInfraError during triage_agent pauses cleanly and resumes at triage.
    sandbox_triage_outage = FakeSandboxRunner(
        pytest_results=[
            SandboxInfraError("Docker daemon unreachable during triage"),
            SandboxResult(exit_code=1, stdout="FAILED test_add", stderr="", duration_ms=15),
            SandboxResult(exit_code=0, stdout="1 passed in 0.03s\n", stderr="", duration_ms=15),
        ]
    )
    llm_triage_outage = FakeLLMClient(
        responses={
            "triage_agent": [_triage_report()],
            "planner_agent": [_fix_plan()],
            "coder_agent": [_good_patch()],
        }
    )
    deps_triage_outage = GraphDeps(
        llm=llm_triage_outage,
        sandbox=sandbox_triage_outage,
        runs_root=tmp_path / "runs_triage_docker",
    )
    triage_cfg = {"configurable": {"thread_id": "thread-fi-triage-docker"}}
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp_triage_docker.db")) as cp_td:
        graph_td = build_graph(deps_triage_outage, cp_td)
        paused_td = await graph_td.ainvoke(
            _initial_state("fi-triage-docker", repo),
            config=triage_cfg,
        )
        assert "__interrupt__" in paused_td
        assert paused_td["status"] == RunStatus.PAUSED_INFRA_ERROR
        assert paused_td["failed_node"] == "triage_agent"
        assert paused_td["last_error"] is not None
        assert paused_td["last_error"].error_type == ErrorType.INFRA_DOCKER_UNAVAILABLE
        assert llm_triage_outage.calls == []

        resumed_td = await graph_td.ainvoke(
            Command(resume=HumanAction(action=HumanActionType.RETRY_FROM_CHECKPOINT)),
            config=triage_cfg,
        )
    assert resumed_td["status"] == RunStatus.AWAITING_APPROVAL
    assert resumed_td["failed_node"] is None
    _assert_source_repo_untouched(repo, head_before)


async def test_approve_forbidden_from_escalated_human_and_source_repo_untouched(
    make_sample_git_repo: Path,
    tmp_path: Path,
    fake_sandbox_fix_passes: FakeSandboxRunner,
) -> None:
    """Verify 0% unverified patch leakage from ESCALATED_HUMAN and untouched source repo."""
    repo = make_sample_git_repo
    head_before = _git_stdout(repo, "rev-parse", "HEAD")
    main_before = _git_stdout(repo, "rev-parse", "refs/heads/main")
    runs_root = tmp_path / "runs"
    run_id = "fi-no-leak"
    thread_cfg = {"configurable": {"thread_id": f"thread-{run_id}"}}

    llm = FakeLLMClient(
        responses={
            "triage_agent": [_triage_report()],
            "planner_agent": [_fix_plan()],
            "coder_agent": [
                _bad_patch("a * b", "Bad patch 1"),
                _bad_patch("a / b", "Bad patch 2"),
                _bad_patch("a ** b", "Bad patch 3"),
            ],
        }
    )
    deps = GraphDeps(
        llm=llm,
        sandbox=fake_sandbox_fix_passes,
        runs_root=runs_root,
    )

    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.db")) as cp:
        graph = build_graph(deps, cp)
        escalated = await graph.ainvoke(_initial_state(run_id, repo), config=thread_cfg)

        assert "__interrupt__" in escalated
        assert escalated["status"] == RunStatus.ESCALATED_HUMAN
        assert capture_unified_diff(Path(escalated["workspace_path"])) == ""

        with pytest.raises(InvalidHumanActionError):
            validate_human_action(
                status=escalated["status"],
                action=HumanAction(action=HumanActionType.APPROVE, create_branch=True),
                revision_round=escalated["revision_round"],
                max_revision_rounds=escalated["config"].budget.max_revision_rounds,
            )

        with pytest.raises(InvalidHumanActionError):
            await graph.ainvoke(
                Command(resume=HumanAction(action=HumanActionType.APPROVE, create_branch=True)),
                config=thread_cfg,
            )

        state_after = await graph.aget_state(thread_cfg)
        assert state_after.values["status"] == RunStatus.ESCALATED_HUMAN

    assert not (runs_root / run_id / "verified.patch").exists()
    assert _git_stdout(repo, "branch", "--list", f"multigents/{run_id}") == ""
    assert _git_stdout(repo, "rev-parse", "refs/heads/main") == main_before
    _assert_source_repo_untouched(repo, head_before)
