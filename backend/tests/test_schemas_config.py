from pathlib import Path

import pytest
from pydantic import ValidationError

from multigents.config import Settings, get_settings
from multigents.schemas import (
    AgentError,
    AttemptRecord,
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
    VerificationResult,
)


def test_budget_defaults_match_spec():
    b = RunBudget()
    assert b.max_repair_attempts == 3
    assert b.max_schema_retries == 2
    assert b.max_infra_retries == 3
    assert b.max_revision_rounds == 3
    assert b.max_total_tokens == 40000
    assert b.sandbox_timeout_sec == 30


def test_status_and_error_enums_complete():
    expected_statuses = {
        "QUEUED",
        "RUNNING",
        "AWAITING_APPROVAL",
        "APPROVED",
        "REJECTED",
        "PAUSED_INFRA_ERROR",
        "UNREPRODUCIBLE",
        "ESCALATED_HUMAN",
    }
    assert {s.value for s in RunStatus} == expected_statuses

    expected_errors = {
        "INFRA_LLM_UNAVAILABLE",
        "INFRA_DOCKER_UNAVAILABLE",
        "SCHEMA_VIOLATION",
        "PATCH_GUARD_REJECTED",
        "VERIFICATION_FAILED",
        "DUPLICATE_PATCH_LOOP",
        "TOKEN_BUDGET_EXHAUSTED",
        "SANDBOX_TIMEOUT",
        "WORKSPACE_ERROR",
        "UNREPRODUCIBLE",
    }
    assert {e.value for e in ErrorType} == expected_errors

    expected_actions = {
        "APPROVE",
        "REJECT",
        "REVISE",
        "RETRY_FROM_CHECKPOINT",
    }
    assert {a.value for a in HumanActionType} == expected_actions


def test_allow_test_edits_lives_only_on_run_config_not_fix_plan():
    cfg = RunConfig(repo_path="C:/tmp/repo", bug_report="fails on empty list")
    assert cfg.allow_test_edits is False
    assert cfg.sandbox_image == "multigents-sandbox:latest"
    assert cfg.test_command == "pytest -q"
    assert "allow_test_edits" not in FixPlan.model_fields


@pytest.mark.parametrize(
    "bad_cmd",
    [
        "pytest; rm -rf /",
        "pytest && whoami",
        "python -c 'import os'",
        "pytest | cat",
        "pytest `id`",
        "pytest $(whoami)",
        "pytest > out.txt",
        "pytest < in.txt",
        "pytest\nwhoami",
        "pytest\rwhoami",
        "",
        "pytest_evil",
    ],
)
def test_run_config_rejects_unsafe_test_command(bad_cmd: str):
    with pytest.raises(ValidationError):
        RunConfig(repo_path="C:/tmp/repo", bug_report="bug", test_command=bad_cmd)


@pytest.mark.parametrize("good_cmd", ["pytest", "pytest -q", "pytest tests/test_app.py -k add"])
def test_run_config_accepts_safe_pytest_command(good_cmd: str):
    cfg = RunConfig(repo_path="C:/tmp/repo", bug_report="bug", test_command=good_cmd)
    assert cfg.test_command == good_cmd


def test_settings_defaults():
    s = Settings(_env_file=None)
    assert s.ollama_base_url == "http://localhost:11434"
    assert s.llm_model == "qwen2.5:7b"
    assert s.postgres_dsn == "postgresql://multigents:multigents@localhost:5433/multigents"
    assert s.sandbox_image == "multigents-sandbox:latest"
    assert s.worker_concurrency == 1
    assert isinstance(get_settings(), Settings)


def test_settings_resolves_repo_root_data_dir_and_env_from_backend_cwd(
    monkeypatch: pytest.MonkeyPatch,
):
    repo_root = Path(__file__).resolve().parents[2]
    monkeypatch.chdir(repo_root / "backend")

    s = Settings(_env_file=None)
    assert s.data_dir == repo_root / "data"
    assert s.runs_dir == repo_root / "data" / "runs"

    env_files = Settings.model_config.get("env_file")
    assert isinstance(env_files, tuple)
    assert (repo_root / ".env") in env_files
    assert ".env" in env_files


def test_core_models_and_pipeline_state_fields():
    err = AgentError(
        node="triage_agent",
        error_type=ErrorType.SCHEMA_VIOLATION,
        message="Invalid JSON",
        recoverable=True,
    )
    assert err.details == {}

    triage = TriageReport(
        failing_tests=["tests/test_app.py::test_add"],
        implicated_files=["app.py"],
        symptom_summary="add subtracts instead of adds",
    )
    plan = FixPlan(
        root_cause="Wrong operator",
        allowed_files=["app.py"],
        strategy="Replace - with +",
        risk_level="low",
    )
    patch = PatchProposal(
        summary="Fix add operator",
        edits=[
            SearchReplaceEdit(
                file_path="app.py",
                search_block="return a - b",
                replace_block="return a + b",
                rationale="Use addition",
            )
        ],
    )
    ver = VerificationResult(
        passed=True,
        pytest_output="1 passed",
        ruff_output="All checks passed!",
        duration_ms=120,
        exit_code=0,
    )
    assert ver.timed_out is False

    action = HumanAction(action=HumanActionType.APPROVE)
    assert action.feedback is None
    assert action.create_branch is False

    rec = AttemptRecord(attempt=1, summary="Fix add", passed=True)
    assert rec.patch_hash is None
    assert rec.error is None

    ev = TraceEvent(
        node="coder_agent",
        event_type="node_exit",
        message="Produced patch",
        timestamp="2026-12-06T00:00:00Z",
    )
    assert ev.latency_ms == 0
    assert ev.tokens_delta == 0

    expected_state_keys = {
        "run_id",
        "thread_id",
        "config",
        "workspace_path",
        "base_commit",
        "triage_report",
        "plan",
        "current_patch",
        "current_diff",
        "verification_result",
        "human_decision",
        "human_feedback",
        "repair_attempt",
        "schema_retry_count",
        "infra_retry_count",
        "revision_round",
        "tokens_used",
        "attempted_patch_hashes",
        "attempt_history",
        "status",
        "failed_node",
        "last_error",
        "export_patch_path",
        "export_branch_name",
        "events",
    }
    assert expected_state_keys.issubset(set(PipelineState.__annotations__.keys()))
    assert PipelineState.__total__ is False
    assert triage.implicated_files == ["app.py"]
    assert plan.risk_level == "low"
    assert len(patch.edits) == 1
