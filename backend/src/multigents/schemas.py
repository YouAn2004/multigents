"""Core enums, Pydantic data contracts and LangGraph state schema for MultiGents."""

import re
from enum import Enum
from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field, field_validator

_FORBIDDEN_SHELL_CHARS = (";", "&", "|", "`", "$", ">", "<", "\n", "\r")
_PYTEST_CMD_PATTERN = re.compile(r"^pytest(?:\s|$)")


class RunStatus(str, Enum):
    """Lifecycle states of a MultiGents pipeline run."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    PAUSED_INFRA_ERROR = "PAUSED_INFRA_ERROR"
    UNREPRODUCIBLE = "UNREPRODUCIBLE"
    ESCALATED_HUMAN = "ESCALATED_HUMAN"


class ErrorType(str, Enum):
    """Typed failure classifications handled by the recovery router."""

    INFRA_LLM_UNAVAILABLE = "INFRA_LLM_UNAVAILABLE"
    INFRA_DOCKER_UNAVAILABLE = "INFRA_DOCKER_UNAVAILABLE"
    SCHEMA_VIOLATION = "SCHEMA_VIOLATION"
    PATCH_GUARD_REJECTED = "PATCH_GUARD_REJECTED"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    DUPLICATE_PATCH_LOOP = "DUPLICATE_PATCH_LOOP"
    TOKEN_BUDGET_EXHAUSTED = "TOKEN_BUDGET_EXHAUSTED"
    SANDBOX_TIMEOUT = "SANDBOX_TIMEOUT"
    WORKSPACE_ERROR = "WORKSPACE_ERROR"
    UNREPRODUCIBLE = "UNREPRODUCIBLE"


class HumanActionType(str, Enum):
    """Permitted human-in-the-loop actions at the approval and recovery gate."""

    APPROVE = "APPROVE"
    REJECT = "REJECT"
    REVISE = "REVISE"
    RETRY_FROM_CHECKPOINT = "RETRY_FROM_CHECKPOINT"


class AgentError(BaseModel):
    """Structured error emitted by a pipeline node for routing and diagnostics."""

    node: str
    error_type: ErrorType
    message: str
    recoverable: bool
    details: dict[str, Any] = Field(default_factory=dict)


class RunBudget(BaseModel):
    """Retry, revision, token and sandbox timeout limits for a single run."""

    max_repair_attempts: int = 3
    max_schema_retries: int = 2
    max_infra_retries: int = 3
    max_revision_rounds: int = 3
    max_total_tokens: int = 40000
    sandbox_timeout_sec: int = 30


class RunConfig(BaseModel):
    """Operator-supplied configuration for a bug repair run."""

    repo_path: str
    bug_report: str
    test_command: str = "pytest -q"
    allow_test_edits: bool = False
    sandbox_image: str = "multigents-sandbox:latest"
    budget: RunBudget = Field(default_factory=RunBudget)

    @field_validator("test_command")
    @classmethod
    def validate_test_command(cls, value: str) -> str:
        """Allow only pytest commands without shell metacharacters."""
        if any(char in value for char in _FORBIDDEN_SHELL_CHARS):
            raise ValueError("test_command contains forbidden shell metacharacters")
        stripped = value.strip()
        if not _PYTEST_CMD_PATTERN.match(stripped):
            raise ValueError("test_command must start with 'pytest'")
        return stripped


class TriageReport(BaseModel):
    """Structured failure triage output produced by the triage agent."""

    failing_tests: list[str]
    implicated_files: list[str]
    symptom_summary: str


class FixPlan(BaseModel):
    """Structured repair plan produced by the planner agent."""

    root_cause: str
    allowed_files: list[str]
    strategy: str
    risk_level: Literal["low", "medium", "high"]


class SearchReplaceEdit(BaseModel):
    """Single deterministic search-and-replace edit targeting one file."""

    file_path: str
    search_block: str
    replace_block: str
    rationale: str


class PatchProposal(BaseModel):
    """Structured patch proposal emitted by the coder agent."""

    summary: str
    edits: list[SearchReplaceEdit]


class VerificationResult(BaseModel):
    """Sandbox pytest and ruff verification outcome."""

    passed: bool
    pytest_output: str
    ruff_output: str
    duration_ms: int
    exit_code: int
    timed_out: bool = False


class HumanAction(BaseModel):
    """Operator decision payload submitted to resume an interrupted run."""

    action: HumanActionType
    feedback: str | None = None
    create_branch: bool = False


class AttemptRecord(BaseModel):
    """Summary record of a single repair attempt for audit and loop detection."""

    attempt: int
    patch_hash: str | None = None
    summary: str
    passed: bool
    error: str | None = None


class TraceEvent(BaseModel):
    """Typed pipeline observability event streamed over SSE."""

    node: str
    event_type: str
    message: str
    timestamp: str
    latency_ms: int = 0
    tokens_delta: int = 0


class PipelineState(TypedDict, total=False):
    """Typed LangGraph state dictionary persisted across checkpoints."""

    run_id: str
    thread_id: str
    config: RunConfig
    workspace_path: str
    base_commit: str
    triage_report: TriageReport | None
    plan: FixPlan | None
    current_patch: PatchProposal | None
    current_diff: str
    verification_result: VerificationResult | None
    human_decision: HumanAction | None
    human_feedback: str | None
    repair_attempt: int
    schema_retry_count: int
    infra_retry_count: int
    revision_round: int
    tokens_used: int
    attempted_patch_hashes: list[str]
    attempt_history: list[AttemptRecord]
    status: RunStatus
    failed_node: str | None
    last_error: AgentError | None
    export_patch_path: str | None
    export_branch_name: str | None
    events: list[TraceEvent]
