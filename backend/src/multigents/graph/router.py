"""Human-action status gating and failure recovery routing for MultiGents."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from multigents.schemas import (
    ErrorType,
    HumanAction,
    HumanActionType,
    PipelineState,
    RunStatus,
    TraceEvent,
)
from multigents.workspace import WorkspaceError, reset_workspace

_ALLOWED_ACTIONS_BY_STATUS: dict[RunStatus, frozenset[HumanActionType]] = {
    RunStatus.AWAITING_APPROVAL: frozenset(
        {
            HumanActionType.APPROVE,
            HumanActionType.REJECT,
            HumanActionType.REVISE,
        }
    ),
    RunStatus.ESCALATED_HUMAN: frozenset(
        {
            HumanActionType.REJECT,
            HumanActionType.REVISE,
        }
    ),
    RunStatus.PAUSED_INFRA_ERROR: frozenset(
        {
            HumanActionType.RETRY_FROM_CHECKPOINT,
            HumanActionType.REJECT,
        }
    ),
}

_RETRYABLE_PATCH_ERRORS = frozenset(
    {
        ErrorType.PATCH_GUARD_REJECTED,
        ErrorType.VERIFICATION_FAILED,
        ErrorType.SANDBOX_TIMEOUT,
    }
)

_INFRA_ERRORS = frozenset(
    {
        ErrorType.INFRA_LLM_UNAVAILABLE,
        ErrorType.INFRA_DOCKER_UNAVAILABLE,
    }
)


class InvalidHumanActionError(Exception):
    """Raised when a human action is forbidden for the current run status or budget."""


def make_trace_event(
    node: str,
    event_type: str,
    message: str,
    *,
    latency_ms: int = 0,
    tokens_delta: int = 0,
) -> TraceEvent:
    """Create a timestamped TraceEvent with UTC ISO-8601 formatting."""
    return TraceEvent(
        node=node,
        event_type=event_type,
        message=message,
        timestamp=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        latency_ms=latency_ms,
        tokens_delta=tokens_delta,
    )


def validate_human_action(
    status: RunStatus,
    action: HumanAction,
    revision_round: int,
    max_revision_rounds: int,
) -> None:
    """Validate that a human action is allowed in the given status and revision budget."""
    allowed = _ALLOWED_ACTIONS_BY_STATUS.get(status)
    if allowed is None:
        raise InvalidHumanActionError(
            f"Human actions are not permitted when run status is {status.value}."
        )
    if action.action not in allowed:
        raise InvalidHumanActionError(
            f"Action {action.action.value} is not permitted when run status is {status.value}."
        )
    if action.action == HumanActionType.REVISE and revision_round >= max_revision_rounds:
        raise InvalidHumanActionError(
            f"Maximum revision rounds ({max_revision_rounds}) already reached."
        )


def _reset_staged_workspace(state: PipelineState) -> None:
    """Reset the isolated workspace back to base_commit when staged on disk."""
    workspace_path = state.get("workspace_path")
    base_commit = state.get("base_commit")
    if workspace_path and base_commit and Path(workspace_path).is_dir():
        try:
            reset_workspace(Path(workspace_path), base_commit)
        except WorkspaceError:
            pass


def _can_retry_coder(state: PipelineState) -> bool:
    """Return True when repair attempts and token usage are both strictly within budget."""
    budget = state["config"].budget
    repair_attempt = state.get("repair_attempt", 0)
    tokens_used = state.get("tokens_used", 0)
    return repair_attempt < budget.max_repair_attempts and tokens_used < budget.max_total_tokens


def recovery_router_node(state: PipelineState) -> dict[str, Any]:
    """Classify the latest AgentError and set the next lifecycle status cleanly."""
    events = list(state.get("events") or [])
    last_error = state.get("last_error")

    if last_error is None:
        _reset_staged_workspace(state)
        event = make_trace_event(
            "recovery_router",
            "escalate",
            "No error payload present; escalating run to human operator.",
        )
        return {
            "status": RunStatus.ESCALATED_HUMAN,
            "events": [*events, event],
        }

    error_type = last_error.error_type

    if error_type in _INFRA_ERRORS:
        event = make_trace_event(
            "recovery_router",
            "pause_infra",
            f"Infrastructure error ({error_type.value}) at {last_error.node}; "
            "pausing for operator retry.",
        )
        return {
            "status": RunStatus.PAUSED_INFRA_ERROR,
            "events": [*events, event],
        }

    if error_type in _RETRYABLE_PATCH_ERRORS and _can_retry_coder(state):
        budget = state["config"].budget
        repair_attempt = state.get("repair_attempt", 0)
        event = make_trace_event(
            "recovery_router",
            "retry_coder",
            f"Retrying coder_agent after {error_type.value} "
            f"(repair attempt {repair_attempt}/{budget.max_repair_attempts}).",
        )
        return {
            "status": RunStatus.RUNNING,
            "events": [*events, event],
        }

    _reset_staged_workspace(state)
    event = make_trace_event(
        "recovery_router",
        "escalate",
        f"Escalating run to human operator after {error_type.value}: {last_error.message}",
    )
    return {
        "status": RunStatus.ESCALATED_HUMAN,
        "events": [*events, event],
    }


def route_after_recovery(state: PipelineState) -> str:
    """Return 'coder_agent' for bounded retries or 'human_gate' for pause/escalation."""
    status = state.get("status")
    if status in (RunStatus.PAUSED_INFRA_ERROR, RunStatus.ESCALATED_HUMAN):
        return "human_gate"

    last_error = state.get("last_error")
    if last_error is None:
        return "human_gate"

    if last_error.error_type in _RETRYABLE_PATCH_ERRORS and _can_retry_coder(state):
        return "coder_agent"

    return "human_gate"
