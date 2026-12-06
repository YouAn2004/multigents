"""Happy-path, revision-gate and human-action validation tests for LangGraph."""

import subprocess
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from multigents.graph import (
    GraphDeps,
    InvalidHumanActionError,
    build_graph,
    validate_human_action,
)
from multigents.llm import LLMResponse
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
    TraceEvent,
    TriageReport,
)


def _git_stdout(cwd: Path, *args: str) -> str:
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
    budget: RunBudget | None = None,
) -> PipelineState:
    return {
        "run_id": run_id,
        "thread_id": f"thread-{run_id}",
        "config": RunConfig(
            repo_path=str(repo_path),
            bug_report="add(1, 2) returns -1 instead of 3",
            budget=budget or RunBudget(),
        ),
    }


async def test_happy_path_interrupts_for_approval_and_exports_patch(
    make_sample_git_repo: Path,
    tmp_path: Path,
    fake_llm_happy,
    fake_sandbox_fix_passes,
) -> None:
    """Verify full run pauses for human approval, preserves source repo and exports patch."""
    repo = make_sample_git_repo
    head_before = _git_stdout(repo, "rev-parse", "HEAD")
    main_before = _git_stdout(repo, "rev-parse", "refs/heads/main")
    runs_root = tmp_path / "runs"
    events: list[TraceEvent] = []

    deps = GraphDeps(
        llm=fake_llm_happy,
        sandbox=fake_sandbox_fix_passes,
        runs_root=runs_root,
        event_sink=events.append,
    )
    graph = build_graph(deps, InMemorySaver())
    run_id = "run-happy-1"
    thread_cfg = {"configurable": {"thread_id": f"thread-{run_id}"}}

    paused = await graph.ainvoke(_initial_state(run_id, repo), config=thread_cfg)

    assert "__interrupt__" in paused
    interrupt_payload = paused["__interrupt__"][0].value
    assert interrupt_payload["status"] == RunStatus.AWAITING_APPROVAL
    assert interrupt_payload["run_id"] == run_id
    assert "+    return a + b" in interrupt_payload["diff"]
    assert interrupt_payload["failed_node"] is None

    assert paused["status"] == RunStatus.AWAITING_APPROVAL
    assert paused["verification_result"] is not None
    assert paused["verification_result"].passed is True
    assert len(paused["attempted_patch_hashes"]) == 1
    assert paused["tokens_used"] == 300

    # Baseline triage must mount read-only, verification must mount read-write.
    assert fake_sandbox_fix_passes.pytest_calls[0]["read_only"] is True
    assert fake_sandbox_fix_passes.pytest_calls[1]["read_only"] is False
    assert fake_sandbox_fix_passes.ruff_calls[0]["files"] == ["app.py"]

    # Source repository remains untouched before human APPROVE.
    assert (repo / "app.py").read_text(encoding="utf-8") == "def add(a, b):\n    return a - b\n"
    assert _git_stdout(repo, "status", "--porcelain") == ""

    resumed = await graph.ainvoke(
        Command(resume=HumanAction(action=HumanActionType.APPROVE, create_branch=True)),
        config=thread_cfg,
    )

    assert resumed["status"] == RunStatus.APPROVED
    patch_file = runs_root / run_id / "verified.patch"
    assert resumed["export_patch_path"] == str(patch_file)
    assert patch_file.exists()
    assert "+    return a + b" in patch_file.read_text(encoding="utf-8")
    assert resumed["export_branch_name"] == f"multigents/{run_id}"

    # Source main branch and working tree remain untouched; exported branch contains fix.
    assert _git_stdout(repo, "rev-parse", "HEAD") == head_before
    assert _git_stdout(repo, "rev-parse", "refs/heads/main") == main_before
    assert (repo / "app.py").read_text(encoding="utf-8") == "def add(a, b):\n    return a - b\n"
    exported_app = _git_stdout(repo, "show", f"refs/heads/multigents/{run_id}:app.py")
    assert "return a + b" in exported_app

    emitted_nodes = {ev.node for ev in events}
    assert {
        "prepare_workspace",
        "triage_agent",
        "planner_agent",
        "coder_agent",
        "patch_and_verify",
        "human_gate",
        "finalize_export",
    }.issubset(emitted_nodes)


async def test_revise_resets_repair_attempt_clears_hashes_and_caps_at_max_rounds(
    make_sample_git_repo: Path,
    tmp_path: Path,
    fake_sandbox_fix_passes,
) -> None:
    """Verify REVISE resets counters, extends token budget when exhausted and enforces round cap."""
    from conftest import FakeLLMClient

    repo = make_sample_git_repo
    runs_root = tmp_path / "runs"

    bad_first_patch = PatchProposal(
        summary="Broken operator on first attempt",
        edits=[
            SearchReplaceEdit(
                file_path="app.py",
                search_block="    return a - b",
                replace_block="    return a * b",
                rationale="Intentional wrong attempt",
            )
        ],
    )
    good_round0 = PatchProposal(
        summary="Initial fix",
        edits=[
            SearchReplaceEdit(
                file_path="app.py",
                search_block="    return a - b",
                replace_block="    return a + b",
                rationale="Add a and b",
            )
        ],
    )
    rev1_patch = PatchProposal(
        summary="Revision 1",
        edits=[
            SearchReplaceEdit(
                file_path="app.py",
                search_block="    return a - b",
                replace_block="    return a + b  # rev 1",
                rationale="Revision 1 comment",
            )
        ],
    )
    rev2_patch = PatchProposal(
        summary="Revision 2",
        edits=[
            SearchReplaceEdit(
                file_path="app.py",
                search_block="    return a - b",
                replace_block="    return a + b  # rev 2",
                rationale="Revision 2 comment",
            )
        ],
    )
    rev3_patch = PatchProposal(
        summary="Revision 3",
        edits=[
            SearchReplaceEdit(
                file_path="app.py",
                search_block="    return a - b",
                replace_block="    return a + b  # rev 3",
                rationale="Revision 3 comment",
            )
        ],
    )

    # First patch fails pytest (repair_attempt -> 1, hash recorded), second passes.
    # Also test token budget extension on REVISE by letting initial budget be small enough
    # to trigger extension when tokens_used >= max_total_tokens.
    llm = FakeLLMClient(
        responses={
            "triage_agent": [
                LLMResponse(
                    parsed=TriageReport(
                        failing_tests=["tests/test_app.py::test_add"],
                        implicated_files=["app.py"],
                        symptom_summary="add() returns a - b",
                    ),
                    raw_text="{}",
                    prompt_tokens=20,
                    completion_tokens=20,
                    total_tokens=40,
                )
            ],
            "planner_agent": [
                LLMResponse(
                    parsed=FixPlan(
                        root_cause="Wrong operator",
                        allowed_files=["app.py"],
                        strategy="Use +",
                        risk_level="low",
                    ),
                    raw_text="{}",
                    prompt_tokens=20,
                    completion_tokens=20,
                    total_tokens=40,
                )
            ],
            "coder_agent": [
                LLMResponse(
                    parsed=bad_first_patch,
                    raw_text="{}",
                    prompt_tokens=20,
                    completion_tokens=20,
                    total_tokens=40,
                ),
                LLMResponse(
                    parsed=good_round0,
                    raw_text="{}",
                    prompt_tokens=20,
                    completion_tokens=20,
                    total_tokens=40,
                ),
                LLMResponse(
                    parsed=rev1_patch,
                    raw_text="{}",
                    prompt_tokens=20,
                    completion_tokens=20,
                    total_tokens=40,
                ),
                LLMResponse(
                    parsed=rev2_patch,
                    raw_text="{}",
                    prompt_tokens=20,
                    completion_tokens=20,
                    total_tokens=40,
                ),
                LLMResponse(
                    parsed=rev3_patch,
                    raw_text="{}",
                    prompt_tokens=20,
                    completion_tokens=20,
                    total_tokens=40,
                ),
            ],
        }
    )

    deps = GraphDeps(
        llm=llm,
        sandbox=fake_sandbox_fix_passes,
        runs_root=runs_root,
    )
    graph = build_graph(deps, InMemorySaver())
    run_id = "run-revise-1"
    thread_cfg = {"configurable": {"thread_id": f"thread-{run_id}"}}

    state = await graph.ainvoke(
        _initial_state(run_id, repo, budget=RunBudget(max_total_tokens=500)),
        config=thread_cfg,
    )
    assert state["status"] == RunStatus.AWAITING_APPROVAL
    assert state["repair_attempt"] == 1
    assert state["revision_round"] == 0
    assert len(state["attempted_patch_hashes"]) == 2
    initial_hashes = list(state["attempted_patch_hashes"])

    # Round 1 REVISE: resets repair_attempt to 0, clears old hashes before re-applying.
    r1 = await graph.ainvoke(
        Command(resume=HumanAction(action=HumanActionType.REVISE, feedback="Add rev 1 note")),
        config=thread_cfg,
    )
    assert r1["status"] == RunStatus.AWAITING_APPROVAL
    assert r1["revision_round"] == 1
    assert r1["repair_attempt"] == 0
    assert r1["human_feedback"] == "Add rev 1 note"
    assert len(r1["attempted_patch_hashes"]) == 1
    assert r1["attempted_patch_hashes"][0] not in initial_hashes
    assert "rev 1" in r1["current_diff"]

    # Planner and triage must NOT be re-run on REVISE.
    assert sum(1 for c in llm.calls if c["node_name"] == "triage_agent") == 1
    assert sum(1 for c in llm.calls if c["node_name"] == "planner_agent") == 1

    # Round 2 & Round 3 REVISE.
    r2 = await graph.ainvoke(
        Command(resume=HumanAction(action=HumanActionType.REVISE, feedback="Add rev 2 note")),
        config=thread_cfg,
    )
    assert r2["revision_round"] == 2

    r3 = await graph.ainvoke(
        Command(resume=HumanAction(action=HumanActionType.REVISE, feedback="Add rev 3 note")),
        config=thread_cfg,
    )
    assert r3["revision_round"] == 3

    # Round 4 REVISE exceeds max_revision_rounds=3 and must raise InvalidHumanActionError.
    with pytest.raises(InvalidHumanActionError):
        await graph.ainvoke(
            Command(resume=HumanAction(action=HumanActionType.REVISE, feedback="Round 4 denied")),
            config=thread_cfg,
        )

    # Verify token budget extension policy when tokens_used >= max_total_tokens.
    tight_run_id = "run-revise-tight-budget"
    tight_cfg = {"configurable": {"thread_id": f"thread-{tight_run_id}"}}
    tight_llm = FakeLLMClient(
        responses={
            "triage_agent": [
                TriageReport(
                    failing_tests=["tests/test_app.py::test_add"],
                    implicated_files=["app.py"],
                    symptom_summary="add() returns a - b",
                )
            ],
            "planner_agent": [
                FixPlan(
                    root_cause="Wrong operator",
                    allowed_files=["app.py"],
                    strategy="Use +",
                    risk_level="low",
                )
            ],
            "coder_agent": [
                LLMResponse(
                    parsed=bad_first_patch,
                    raw_text="{}",
                    prompt_tokens=60,
                    completion_tokens=60,
                    total_tokens=120,
                ),
                LLMResponse(
                    parsed=rev1_patch,
                    raw_text="{}",
                    prompt_tokens=10,
                    completion_tokens=10,
                    total_tokens=20,
                ),
            ],
        },
        default_tokens=40,
    )
    tight_graph = build_graph(
        GraphDeps(llm=tight_llm, sandbox=fake_sandbox_fix_passes, runs_root=runs_root),
        InMemorySaver(),
    )
    # 40 (triage) + 40 (planner) + 120 (coder) = 200 >= max_total_tokens=200 -> ESCALATED_HUMAN
    escalated = await tight_graph.ainvoke(
        _initial_state(tight_run_id, repo, budget=RunBudget(max_total_tokens=200)),
        config=tight_cfg,
    )
    assert escalated["status"] == RunStatus.ESCALATED_HUMAN
    assert escalated["tokens_used"] == 200

    resumed_tight = await tight_graph.ainvoke(
        Command(resume=HumanAction(action=HumanActionType.REVISE, feedback="Use + operator")),
        config=tight_cfg,
    )
    assert resumed_tight["status"] == RunStatus.AWAITING_APPROVAL
    assert resumed_tight["config"].budget.max_total_tokens == 20200
    assert resumed_tight["revision_round"] == 1


async def test_reject_ends_cleanly_without_mutating_source_repo(
    make_sample_git_repo: Path,
    tmp_path: Path,
    fake_llm_happy,
    fake_sandbox_fix_passes,
) -> None:
    """Verify REJECT ends run cleanly without exporting patches or altering source repo."""
    repo = make_sample_git_repo
    head_before = _git_stdout(repo, "rev-parse", "HEAD")
    runs_root = tmp_path / "runs"

    deps = GraphDeps(
        llm=fake_llm_happy,
        sandbox=fake_sandbox_fix_passes,
        runs_root=runs_root,
    )
    graph = build_graph(deps, InMemorySaver())
    run_id = "run-reject-1"
    thread_cfg = {"configurable": {"thread_id": f"thread-{run_id}"}}

    paused = await graph.ainvoke(_initial_state(run_id, repo), config=thread_cfg)
    assert paused["status"] == RunStatus.AWAITING_APPROVAL

    rejected = await graph.ainvoke(
        Command(resume=HumanAction(action=HumanActionType.REJECT)),
        config=thread_cfg,
    )

    assert rejected["status"] == RunStatus.REJECTED
    assert rejected.get("export_patch_path") is None
    assert rejected.get("export_branch_name") is None
    assert not (runs_root / run_id / "verified.patch").exists()
    assert _git_stdout(repo, "rev-parse", "HEAD") == head_before
    assert _git_stdout(repo, "branch", "--list", f"multigents/{run_id}") == ""
    assert (repo / "app.py").read_text(encoding="utf-8") == "def add(a, b):\n    return a - b\n"


def test_validate_human_action_status_gates_and_revision_cap() -> None:
    """Verify validate_human_action enforces status gating and max_revision_rounds."""
    # AWAITING_APPROVAL permits APPROVE, REJECT, REVISE; forbids RETRY_FROM_CHECKPOINT.
    validate_human_action(
        RunStatus.AWAITING_APPROVAL,
        HumanAction(action=HumanActionType.APPROVE),
        revision_round=0,
        max_revision_rounds=3,
    )
    validate_human_action(
        RunStatus.AWAITING_APPROVAL,
        HumanAction(action=HumanActionType.REJECT),
        revision_round=0,
        max_revision_rounds=3,
    )
    validate_human_action(
        RunStatus.AWAITING_APPROVAL,
        HumanAction(action=HumanActionType.REVISE, feedback="fix edge case"),
        revision_round=2,
        max_revision_rounds=3,
    )
    with pytest.raises(InvalidHumanActionError):
        validate_human_action(
            RunStatus.AWAITING_APPROVAL,
            HumanAction(action=HumanActionType.RETRY_FROM_CHECKPOINT),
            revision_round=0,
            max_revision_rounds=3,
        )

    # ESCALATED_HUMAN forbids APPROVE (0% unverified patch leakage) and RETRY_FROM_CHECKPOINT.
    with pytest.raises(InvalidHumanActionError):
        validate_human_action(
            RunStatus.ESCALATED_HUMAN,
            HumanAction(action=HumanActionType.APPROVE),
            revision_round=0,
            max_revision_rounds=3,
        )
    with pytest.raises(InvalidHumanActionError):
        validate_human_action(
            RunStatus.ESCALATED_HUMAN,
            HumanAction(action=HumanActionType.RETRY_FROM_CHECKPOINT),
            revision_round=0,
            max_revision_rounds=3,
        )
    validate_human_action(
        RunStatus.ESCALATED_HUMAN,
        HumanAction(action=HumanActionType.REJECT),
        revision_round=0,
        max_revision_rounds=3,
    )
    validate_human_action(
        RunStatus.ESCALATED_HUMAN,
        HumanAction(action=HumanActionType.REVISE, feedback="try again"),
        revision_round=0,
        max_revision_rounds=3,
    )

    # PAUSED_INFRA_ERROR permits RETRY_FROM_CHECKPOINT and REJECT only.
    validate_human_action(
        RunStatus.PAUSED_INFRA_ERROR,
        HumanAction(action=HumanActionType.RETRY_FROM_CHECKPOINT),
        revision_round=0,
        max_revision_rounds=3,
    )
    validate_human_action(
        RunStatus.PAUSED_INFRA_ERROR,
        HumanAction(action=HumanActionType.REJECT),
        revision_round=0,
        max_revision_rounds=3,
    )
    for forbidden in (HumanActionType.APPROVE, HumanActionType.REVISE):
        with pytest.raises(InvalidHumanActionError):
            validate_human_action(
                RunStatus.PAUSED_INFRA_ERROR,
                HumanAction(action=forbidden),
                revision_round=0,
                max_revision_rounds=3,
            )

    # Non-gated statuses disallow all human actions.
    with pytest.raises(InvalidHumanActionError):
        validate_human_action(
            RunStatus.RUNNING,
            HumanAction(action=HumanActionType.APPROVE),
            revision_round=0,
            max_revision_rounds=3,
        )

    # REVISE blocked once revision_round >= max_revision_rounds.
    with pytest.raises(InvalidHumanActionError):
        validate_human_action(
            RunStatus.AWAITING_APPROVAL,
            HumanAction(action=HumanActionType.REVISE, feedback="exceeded"),
            revision_round=3,
            max_revision_rounds=3,
        )


async def test_revise_after_prepare_workspace_failure_escalates_cleanly(
    tmp_path: Path,
    fake_llm_happy,
    fake_sandbox_fix_passes,
) -> None:
    """Verify REVISE after prepare_workspace failure returns WORKSPACE_ERROR instead of KeyError."""
    missing_repo = tmp_path / "does_not_exist"
    runs_root = tmp_path / "runs"
    events: list[TraceEvent] = []

    deps = GraphDeps(
        llm=fake_llm_happy,
        sandbox=fake_sandbox_fix_passes,
        runs_root=runs_root,
        event_sink=events.append,
    )
    graph = build_graph(deps, InMemorySaver())
    run_id = "run-missing-workspace-revise"
    thread_cfg = {"configurable": {"thread_id": f"thread-{run_id}"}}

    paused = await graph.ainvoke(_initial_state(run_id, missing_repo), config=thread_cfg)
    assert "__interrupt__" in paused
    assert paused["status"] == RunStatus.ESCALATED_HUMAN
    assert paused["failed_node"] == "prepare_workspace"
    assert paused["last_error"] is not None
    assert paused["last_error"].error_type == ErrorType.WORKSPACE_ERROR

    resumed = await graph.ainvoke(
        Command(resume=HumanAction(action=HumanActionType.REVISE, feedback="try coder anyway")),
        config=thread_cfg,
    )
    assert "__interrupt__" in resumed
    assert resumed["status"] == RunStatus.ESCALATED_HUMAN
    assert resumed["failed_node"] == "coder_agent"
    assert resumed["last_error"] is not None
    assert resumed["last_error"].error_type == ErrorType.WORKSPACE_ERROR
    assert any(
        ev.node == "coder_agent" and ev.event_type == "node_error" for ev in events
    )
    assert fake_llm_happy.calls == []

