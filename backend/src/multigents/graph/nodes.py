"""LangGraph node implementations for MultiGents pipeline orchestration."""

import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal, Protocol, TypeVar

from langgraph.graph import END
from langgraph.types import Command, interrupt
from pydantic import BaseModel, ValidationError

from multigents.graph.router import (
    InvalidHumanActionError,
    make_trace_event,
    validate_human_action,
)
from multigents.llm import LLMClient, LLMInfraError, LLMResponse, LLMSchemaError
from multigents.patch_guard import PatchGuardError, validate_and_apply_patch
from multigents.prompts import (
    build_coder_prompt,
    build_planner_prompt,
    build_schema_repair_prompt,
    build_triage_prompt,
    slice_file_with_lines,
    truncate_log,
)
from multigents.sandbox import SandboxInfraError, SandboxRunner
from multigents.schemas import (
    AgentError,
    AttemptRecord,
    ErrorType,
    FixPlan,
    HumanAction,
    HumanActionType,
    PatchProposal,
    PipelineState,
    RunStatus,
    TraceEvent,
    TriageReport,
    VerificationResult,
)
from multigents.workspace import (
    WorkspaceError,
    reset_workspace,
)
from multigents.workspace import (
    finalize_export as export_verified_patch,
)
from multigents.workspace import (
    prepare_workspace as stage_workspace,
)

T = TypeVar("T", bound=BaseModel)

_IGNORED_TREE_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", ".ruff_cache"})
_HUMAN_GATE_DESTINATIONS = Literal[
    "finalize_export",
    "coder_agent",
    "triage_agent",
    "planner_agent",
    "patch_and_verify",
    "__end__",
]


class GraphDepsProtocol(Protocol):
    """Typed dependency contract consumed by graph node callables."""

    llm: LLMClient
    sandbox: SandboxRunner
    runs_root: Path
    sleep_fn: Callable[[float], Awaitable[None]]
    event_sink: Callable[[TraceEvent], None] | None


def _emit(
    events: list[TraceEvent],
    event_sink: Callable[[TraceEvent], None] | None,
    node: str,
    event_type: str,
    message: str,
    *,
    latency_ms: int = 0,
    tokens_delta: int = 0,
) -> TraceEvent:
    """Append a TraceEvent to events and forward it to event_sink if provided."""
    event = make_trace_event(
        node,
        event_type,
        message,
        latency_ms=latency_ms,
        tokens_delta=tokens_delta,
    )
    events.append(event)
    if event_sink is not None:
        event_sink(event)
    return event


def _combine_output(stdout: str, stderr: str) -> str:
    """Combine non-empty stdout and stderr streams cleanly."""
    parts = [part for part in (stdout, stderr) if part]
    return "\n".join(parts)


def _safe_reset_workspace(workspace_path: str | None, base_commit: str | None) -> None:
    """Reset workspace to base_commit when staged on disk."""
    if workspace_path and base_commit and Path(workspace_path).is_dir():
        try:
            reset_workspace(Path(workspace_path), base_commit)
        except WorkspaceError:
            pass


def _collect_file_tree(workspace_root: Path, max_entries: int = 300) -> list[str]:
    """Return a bounded deterministic list of relative POSIX file paths excluding .git."""
    root = workspace_root.resolve()
    entries: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(name for name in dirnames if name not in _IGNORED_TREE_DIRS)
        for filename in sorted(filenames):
            full_path = Path(dirpath) / filename
            if full_path.is_symlink():
                continue
            rel = full_path.relative_to(root).as_posix()
            entries.append(rel)
            if len(entries) >= max_entries:
                return entries
    return entries


def _safe_read_sliced(workspace_root: Path, rel_path: str, max_chars: int = 8000) -> str | None:
    """Read and line-slice a relative regular file inside workspace_root if safe."""
    if not rel_path or rel_path.startswith(("/", "\\")) or ".." in rel_path.replace("\\", "/"):
        return None
    root = workspace_root.resolve()
    candidate = (root / rel_path.replace("\\", "/")).resolve()
    if (
        candidate == root
        or not candidate.is_relative_to(root)
        or candidate.is_symlink()
        or not candidate.is_file()
    ):
        return None
    return slice_file_with_lines(candidate, max_chars=max_chars)


def _select_triage_snippets(
    workspace_root: Path,
    file_tree: list[str],
    failing_output: str,
    max_files: int = 5,
) -> dict[str, str]:
    """Select bounded file snippets prioritising files referenced in failing_output."""
    chosen: list[str] = []
    for rel_path in file_tree:
        if rel_path in failing_output or Path(rel_path).name in failing_output:
            chosen.append(rel_path)
            if len(chosen) >= max_files:
                break

    if len(chosen) < max_files:
        py_files = [
            path
            for path in file_tree
            if path.endswith(".py") and path not in chosen
        ]
        # Prioritise non-test source modules before test modules.
        py_files.sort(
            key=lambda path: ("tests/" in path or Path(path).name.startswith("test_"), path)
        )
        for path in py_files:
            chosen.append(path)
            if len(chosen) >= max_files:
                break

    snippets: dict[str, str] = {}
    for rel_path in chosen:
        sliced = _safe_read_sliced(workspace_root, rel_path, max_chars=4000)
        if sliced is not None:
            snippets[rel_path] = sliced
    return snippets


def _build_coder_feedback(state: PipelineState) -> str | None:
    """Assemble prior error, verification and human feedback for coder_agent."""
    sections: list[str] = []
    human_feedback = state.get("human_feedback")
    if human_feedback:
        sections.append(f"Operator revision feedback:\n{human_feedback}")

    last_error = state.get("last_error")
    if last_error is not None:
        sections.append(f"Previous error ({last_error.error_type.value}): {last_error.message}")

    verification = state.get("verification_result")
    if verification is not None and not verification.passed:
        if verification.ruff_output.strip():
            sections.append(f"Ruff output:\n{truncate_log(verification.ruff_output, 1500)}")
        if verification.pytest_output.strip():
            sections.append(f"Pytest output:\n{truncate_log(verification.pytest_output, 2500)}")

    return "\n\n".join(sections) if sections else None


def _coerce_human_action(raw_decision: Any) -> HumanAction:
    """Coerce an interrupt resume payload into a validated HumanAction."""
    if isinstance(raw_decision, HumanAction):
        return raw_decision
    if isinstance(raw_decision, dict):
        try:
            return HumanAction.model_validate(raw_decision)
        except ValidationError as exc:
            raise InvalidHumanActionError(f"Invalid human decision payload: {exc}") from exc
    if isinstance(raw_decision, str):
        try:
            return HumanAction(action=HumanActionType(raw_decision))
        except ValueError as exc:
            raise InvalidHumanActionError(f"Unknown human action: {raw_decision!r}") from exc
    raise InvalidHumanActionError(f"Unsupported human decision type: {type(raw_decision)!r}")


async def _invoke_llm_with_resilience(
    *,
    deps: GraphDepsProtocol,
    state: PipelineState,
    node_name: str,
    system_prompt: str,
    user_prompt: str,
    response_model: type[T],
    events: list[TraceEvent],
) -> tuple[LLMResponse[T] | None, dict[str, Any]]:
    """Call structured LLM with bounded infra backoff, schema repair and token ceiling checks."""
    budget = state["config"].budget
    tokens_used = state.get("tokens_used", 0)
    schema_retry_count = state.get("schema_retry_count", 0)
    infra_retry_count = state.get("infra_retry_count", 0)

    if tokens_used >= budget.max_total_tokens:
        msg = f"[{node_name}] Token budget exhausted ({tokens_used}/{budget.max_total_tokens})."
        _emit(events, deps.event_sink, node_name, "node_error", msg)
        return None, {
            "tokens_used": tokens_used,
            "schema_retry_count": schema_retry_count,
            "infra_retry_count": infra_retry_count,
            "failed_node": node_name,
            "last_error": AgentError(
                node=node_name,
                error_type=ErrorType.TOKEN_BUDGET_EXHAUSTED,
                message=msg,
                recoverable=False,
                details={
                    "tokens_used": tokens_used,
                    "max_total_tokens": budget.max_total_tokens,
                },
            ),
            "events": events,
        }

    local_infra_retries = 0
    local_schema_retries = 0
    current_user_prompt = user_prompt

    while True:
        call_start = time.monotonic()
        try:
            response = await deps.llm.generate_structured(
                system_prompt=system_prompt,
                user_prompt=current_user_prompt,
                response_model=response_model,
                node_name=node_name,
            )
        except LLMInfraError as exc:
            latency_ms = int((time.monotonic() - call_start) * 1000)
            if local_infra_retries < budget.max_infra_retries:
                delay = float(2**local_infra_retries)
                local_infra_retries += 1
                _emit(
                    events,
                    deps.event_sink,
                    node_name,
                    "infra_retry",
                    f"[{node_name}] LLM infra error ({exc.message}); retrying in {delay:.1f}s "
                    f"({local_infra_retries}/{budget.max_infra_retries}).",
                    latency_ms=latency_ms,
                )
                await deps.sleep_fn(delay)
                continue

            msg = (
                f"[{node_name}] LLM unavailable after {local_infra_retries} retries: "
                f"{exc.message}"
            )
            _emit(events, deps.event_sink, node_name, "node_error", msg, latency_ms=latency_ms)
            return None, {
                "tokens_used": tokens_used,
                "schema_retry_count": schema_retry_count + local_schema_retries,
                "infra_retry_count": infra_retry_count + local_infra_retries,
                "failed_node": node_name,
                "last_error": AgentError(
                    node=node_name,
                    error_type=ErrorType.INFRA_LLM_UNAVAILABLE,
                    message=msg,
                    recoverable=True,
                ),
                "events": events,
            }
        except LLMSchemaError as exc:
            latency_ms = int((time.monotonic() - call_start) * 1000)
            if local_schema_retries < budget.max_schema_retries:
                local_schema_retries += 1
                _emit(
                    events,
                    deps.event_sink,
                    node_name,
                    "schema_retry",
                    f"[{node_name}] Schema violation; attempting repair "
                    f"({local_schema_retries}/{budget.max_schema_retries}).",
                    latency_ms=latency_ms,
                )
                current_user_prompt = build_schema_repair_prompt(
                    original_user_prompt=user_prompt,
                    raw_output=exc.raw_text,
                    validation_error=exc.validation_error,
                )
                continue

            msg = (
                f"[{node_name}] Schema violation persisted after {local_schema_retries} "
                f"repair retries: {exc.validation_error}"
            )
            _emit(events, deps.event_sink, node_name, "node_error", msg, latency_ms=latency_ms)
            return None, {
                "tokens_used": tokens_used,
                "schema_retry_count": schema_retry_count + local_schema_retries,
                "infra_retry_count": infra_retry_count + local_infra_retries,
                "failed_node": node_name,
                "last_error": AgentError(
                    node=node_name,
                    error_type=ErrorType.SCHEMA_VIOLATION,
                    message=msg,
                    recoverable=False,
                    details={"raw_text": exc.raw_text},
                ),
                "events": events,
            }

        latency_ms = int((time.monotonic() - call_start) * 1000)
        tokens_used += response.total_tokens
        if tokens_used >= budget.max_total_tokens:
            msg = f"[{node_name}] Token budget exhausted ({tokens_used}/{budget.max_total_tokens})."
            _emit(
                events,
                deps.event_sink,
                node_name,
                "node_error",
                msg,
                latency_ms=latency_ms,
                tokens_delta=response.total_tokens,
            )
            return None, {
                "tokens_used": tokens_used,
                "schema_retry_count": schema_retry_count + local_schema_retries,
                "infra_retry_count": infra_retry_count + local_infra_retries,
                "failed_node": node_name,
                "last_error": AgentError(
                    node=node_name,
                    error_type=ErrorType.TOKEN_BUDGET_EXHAUSTED,
                    message=msg,
                    recoverable=False,
                    details={
                        "tokens_used": tokens_used,
                        "max_total_tokens": budget.max_total_tokens,
                    },
                ),
                "events": events,
            }

        return response, {
            "tokens_used": tokens_used,
            "schema_retry_count": schema_retry_count + local_schema_retries,
            "infra_retry_count": infra_retry_count + local_infra_retries,
            "events": events,
            "_latency_ms": latency_ms,
            "_tokens_delta": response.total_tokens,
        }


def create_nodes(deps: GraphDepsProtocol) -> dict[str, Callable[..., Any]]:
    """Bind GraphDeps into all pipeline node callables."""

    def prepare_workspace(state: PipelineState) -> dict[str, Any]:
        node_start = time.monotonic()
        config = state["config"]
        run_id = state["run_id"]
        events = list(state.get("events") or [])

        base_defaults: dict[str, Any] = {
            "repair_attempt": state.get("repair_attempt", 0),
            "schema_retry_count": state.get("schema_retry_count", 0),
            "infra_retry_count": state.get("infra_retry_count", 0),
            "revision_round": state.get("revision_round", 0),
            "tokens_used": state.get("tokens_used", 0),
            "attempted_patch_hashes": list(state.get("attempted_patch_hashes") or []),
            "attempt_history": list(state.get("attempt_history") or []),
            "current_diff": state.get("current_diff", ""),
            "status": RunStatus.RUNNING,
        }

        try:
            info = stage_workspace(Path(config.repo_path), deps.runs_root / run_id)
        except WorkspaceError as exc:
            latency_ms = int((time.monotonic() - node_start) * 1000)
            msg = f"Workspace staging failed: {exc}"
            _emit(
                events,
                deps.event_sink,
                "prepare_workspace",
                "node_error",
                msg,
                latency_ms=latency_ms,
            )
            return {
                **base_defaults,
                "status": RunStatus.ESCALATED_HUMAN,
                "failed_node": "prepare_workspace",
                "last_error": AgentError(
                    node="prepare_workspace",
                    error_type=exc.error_type,
                    message=msg,
                    recoverable=False,
                ),
                "events": events,
            }

        latency_ms = int((time.monotonic() - node_start) * 1000)
        _emit(
            events,
            deps.event_sink,
            "prepare_workspace",
            "node_exit",
            f"Workspace staged at {info.workspace_path} (base {info.base_commit[:8]}).",
            latency_ms=latency_ms,
        )
        return {
            **base_defaults,
            "workspace_path": str(info.workspace_path),
            "base_commit": info.base_commit,
            "failed_node": None,
            "last_error": None,
            "events": events,
        }

    async def triage_agent(state: PipelineState) -> dict[str, Any]:
        node_start = time.monotonic()
        config = state["config"]
        workspace_root = Path(state["workspace_path"])
        events = list(state.get("events") or [])

        try:
            sandbox_res = deps.sandbox.run_pytest(
                workspace_path=workspace_root,
                test_command=config.test_command,
                read_only=True,
                timeout_sec=config.budget.sandbox_timeout_sec,
                image=config.sandbox_image,
            )
        except SandboxInfraError as exc:
            latency_ms = int((time.monotonic() - node_start) * 1000)
            _emit(
                events,
                deps.event_sink,
                "triage_agent",
                "node_error",
                f"Docker sandbox unavailable during triage: {exc.message}",
                latency_ms=latency_ms,
            )
            return {
                "failed_node": "triage_agent",
                "last_error": AgentError(
                    node="triage_agent",
                    error_type=ErrorType.INFRA_DOCKER_UNAVAILABLE,
                    message=exc.message,
                    recoverable=True,
                ),
                "events": events,
            }

        if sandbox_res.exit_code == 0 and not sandbox_res.timed_out:
            latency_ms = int((time.monotonic() - node_start) * 1000)
            _emit(
                events,
                deps.event_sink,
                "triage_agent",
                "unreproducible",
                "Baseline test command passed; bug could not be reproduced.",
                latency_ms=latency_ms,
            )
            return {
                "status": RunStatus.UNREPRODUCIBLE,
                "failed_node": None,
                "last_error": None,
                "events": events,
            }

        failing_output = _combine_output(sandbox_res.stdout, sandbox_res.stderr)
        file_tree = _collect_file_tree(workspace_root)
        file_snippets = _select_triage_snippets(workspace_root, file_tree, failing_output)
        sys_prompt, usr_prompt = build_triage_prompt(
            bug_report=config.bug_report,
            file_tree=file_tree,
            failing_output=failing_output,
            file_snippets=file_snippets,
        )

        response, meta = await _invoke_llm_with_resilience(
            deps=deps,
            state=state,
            node_name="triage_agent",
            system_prompt=sys_prompt,
            user_prompt=usr_prompt,
            response_model=TriageReport,
            events=events,
        )
        if response is None:
            return meta

        latency_ms = meta.pop("_latency_ms")
        tokens_delta = meta.pop("_tokens_delta")
        _emit(
            events,
            deps.event_sink,
            "triage_agent",
            "node_exit",
            f"Triage identified {len(response.parsed.implicated_files)} implicated file(s).",
            latency_ms=latency_ms,
            tokens_delta=tokens_delta,
        )
        return {
            **meta,
            "triage_report": response.parsed,
            "failed_node": None,
            "last_error": None,
        }

    async def planner_agent(state: PipelineState) -> dict[str, Any]:
        config = state["config"]
        triage = state.get("triage_report")
        workspace_raw = state.get("workspace_path")
        events = list(state.get("events") or [])

        if not workspace_raw or triage is None:
            msg = "Missing workspace_path or TriageReport for planner_agent."
            _emit(events, deps.event_sink, "planner_agent", "node_error", msg)
            return {
                "failed_node": "planner_agent",
                "last_error": AgentError(
                    node="planner_agent",
                    error_type=ErrorType.WORKSPACE_ERROR,
                    message=msg,
                    recoverable=False,
                ),
                "events": events,
            }

        workspace_root = Path(workspace_raw)

        snippets: dict[str, str] = {}
        for rel_path in triage.implicated_files[:8]:
            sliced = _safe_read_sliced(workspace_root, rel_path, max_chars=8000)
            if sliced is not None:
                snippets[rel_path] = sliced

        sys_prompt, usr_prompt = build_planner_prompt(
            bug_report=config.bug_report,
            triage=triage,
            file_snippets=snippets,
        )
        response, meta = await _invoke_llm_with_resilience(
            deps=deps,
            state=state,
            node_name="planner_agent",
            system_prompt=sys_prompt,
            user_prompt=usr_prompt,
            response_model=FixPlan,
            events=events,
        )
        if response is None:
            return meta

        latency_ms = meta.pop("_latency_ms")
        tokens_delta = meta.pop("_tokens_delta")
        _emit(
            events,
            deps.event_sink,
            "planner_agent",
            "node_exit",
            f"Planned repair across {len(response.parsed.allowed_files)} allowed file(s).",
            latency_ms=latency_ms,
            tokens_delta=tokens_delta,
        )
        return {
            **meta,
            "plan": response.parsed,
            "failed_node": None,
            "last_error": None,
        }

    async def coder_agent(state: PipelineState) -> dict[str, Any]:
        plan = state.get("plan")
        workspace_raw = state.get("workspace_path")
        events = list(state.get("events") or [])

        if not workspace_raw or plan is None:
            msg = "Missing workspace_path or FixPlan for coder_agent."
            _emit(events, deps.event_sink, "coder_agent", "node_error", msg)
            return {
                "current_diff": "",
                "failed_node": "coder_agent",
                "last_error": AgentError(
                    node="coder_agent",
                    error_type=ErrorType.WORKSPACE_ERROR,
                    message=msg,
                    recoverable=False,
                ),
                "events": events,
            }

        workspace_root = Path(workspace_raw)

        allowed_contents: dict[str, str] = {}
        for rel_path in plan.allowed_files:
            sliced = _safe_read_sliced(workspace_root, rel_path, max_chars=8000)
            if sliced is not None:
                allowed_contents[rel_path] = sliced

        feedback = _build_coder_feedback(state)
        sys_prompt, usr_prompt = build_coder_prompt(
            plan=plan,
            allowed_file_contents=allowed_contents,
            feedback=feedback,
        )
        response, meta = await _invoke_llm_with_resilience(
            deps=deps,
            state=state,
            node_name="coder_agent",
            system_prompt=sys_prompt,
            user_prompt=usr_prompt,
            response_model=PatchProposal,
            events=events,
        )
        if response is None:
            return {**meta, "current_diff": ""}

        latency_ms = meta.pop("_latency_ms")
        tokens_delta = meta.pop("_tokens_delta")
        _emit(
            events,
            deps.event_sink,
            "coder_agent",
            "node_exit",
            f"Generated patch proposal with {len(response.parsed.edits)} edit(s).",
            latency_ms=latency_ms,
            tokens_delta=tokens_delta,
        )
        return {
            **meta,
            "current_patch": response.parsed,
            "failed_node": None,
            "last_error": None,
        }

    def patch_and_verify(state: PipelineState) -> dict[str, Any]:
        node_start = time.monotonic()
        config = state["config"]
        workspace_raw = state.get("workspace_path")
        base_commit = state.get("base_commit")
        plan = state.get("plan")
        current_patch = state.get("current_patch")
        repair_attempt = state.get("repair_attempt", 0)
        attempted_hashes = list(state.get("attempted_patch_hashes") or [])
        attempt_history = list(state.get("attempt_history") or [])
        events = list(state.get("events") or [])

        if not workspace_raw or not base_commit or plan is None or current_patch is None:
            _safe_reset_workspace(workspace_raw, base_commit)
            msg = "Missing workspace, base_commit, FixPlan or PatchProposal in patch_and_verify."
            _emit(events, deps.event_sink, "patch_and_verify", "node_error", msg)
            return {
                "current_diff": "",
                "failed_node": "patch_and_verify",
                "last_error": AgentError(
                    node="patch_and_verify",
                    error_type=ErrorType.WORKSPACE_ERROR,
                    message=msg,
                    recoverable=False,
                ),
                "events": events,
            }

        workspace_path = Path(workspace_raw)

        try:
            validated = validate_and_apply_patch(
                workspace_path=workspace_path,
                base_commit=base_commit,
                proposal=current_patch,
                allowed_files=plan.allowed_files,
                allow_test_edits=config.allow_test_edits,
                attempted_patch_hashes=attempted_hashes,
            )
        except PatchGuardError as exc:
            _safe_reset_workspace(str(workspace_path), base_commit)
            latency_ms = int((time.monotonic() - node_start) * 1000)
            if exc.error_type == ErrorType.DUPLICATE_PATCH_LOOP:
                record = AttemptRecord(
                    attempt=repair_attempt + 1,
                    patch_hash=None,
                    summary=current_patch.summary,
                    passed=False,
                    error=exc.message,
                )
                _emit(
                    events,
                    deps.event_sink,
                    "patch_and_verify",
                    "node_error",
                    f"Duplicate patch loop detected: {exc.message}",
                    latency_ms=latency_ms,
                )
                return {
                    "attempt_history": [*attempt_history, record],
                    "current_diff": "",
                    "failed_node": "patch_and_verify",
                    "last_error": AgentError(
                        node="patch_and_verify",
                        error_type=ErrorType.DUPLICATE_PATCH_LOOP,
                        message=exc.message,
                        recoverable=False,
                        details={"reason_code": exc.reason_code},
                    ),
                    "events": events,
                }

            next_attempt = repair_attempt + 1
            record = AttemptRecord(
                attempt=next_attempt,
                patch_hash=None,
                summary=current_patch.summary,
                passed=False,
                error=f"{exc.reason_code}: {exc.message}",
            )
            _emit(
                events,
                deps.event_sink,
                "patch_and_verify",
                "patch_rejected",
                f"Patch Guard rejected proposal ({exc.reason_code}): {exc.message}",
                latency_ms=latency_ms,
            )
            return {
                "repair_attempt": next_attempt,
                "attempt_history": [*attempt_history, record],
                "current_diff": "",
                "failed_node": "patch_and_verify",
                "last_error": AgentError(
                    node="patch_and_verify",
                    error_type=ErrorType.PATCH_GUARD_REJECTED,
                    message=exc.message,
                    recoverable=True,
                    details={"reason_code": exc.reason_code},
                ),
                "events": events,
            }
        except WorkspaceError as exc:
            _safe_reset_workspace(str(workspace_path), base_commit)
            latency_ms = int((time.monotonic() - node_start) * 1000)
            msg = f"Workspace failure during patch application: {exc}"
            _emit(
                events,
                deps.event_sink,
                "patch_and_verify",
                "node_error",
                msg,
                latency_ms=latency_ms,
            )
            return {
                "current_diff": "",
                "failed_node": "patch_and_verify",
                "last_error": AgentError(
                    node="patch_and_verify",
                    error_type=exc.error_type,
                    message=msg,
                    recoverable=False,
                ),
                "events": events,
            }

        def _timeout_update(
            *,
            stage_label: str,
            pytest_output: str,
            ruff_output: str,
            duration_ms: int,
            exit_code: int,
        ) -> dict[str, Any]:
            _safe_reset_workspace(str(workspace_path), base_commit)
            next_attempt = repair_attempt + 1
            ver_res = VerificationResult(
                passed=False,
                pytest_output=pytest_output,
                ruff_output=ruff_output,
                duration_ms=duration_ms,
                exit_code=exit_code,
                timed_out=True,
            )
            record = AttemptRecord(
                attempt=next_attempt,
                patch_hash=validated.patch_hash,
                summary=current_patch.summary,
                passed=False,
                error=f"{stage_label} timed out in sandbox",
            )
            _emit(
                events,
                deps.event_sink,
                "patch_and_verify",
                "sandbox_timeout",
                f"{stage_label} timed out inside sandbox.",
                latency_ms=int((time.monotonic() - node_start) * 1000),
            )
            return {
                "attempted_patch_hashes": [*attempted_hashes, validated.patch_hash],
                "current_diff": validated.diff,
                "repair_attempt": next_attempt,
                "verification_result": ver_res,
                "attempt_history": [*attempt_history, record],
                "failed_node": "patch_and_verify",
                "last_error": AgentError(
                    node="patch_and_verify",
                    error_type=ErrorType.SANDBOX_TIMEOUT,
                    message=f"{stage_label} timed out inside sandbox.",
                    recoverable=True,
                ),
                "events": events,
            }

        try:
            ruff_res = deps.sandbox.run_ruff(
                workspace_path=workspace_path,
                files=validated.edited_files,
                timeout_sec=config.budget.sandbox_timeout_sec,
                image=config.sandbox_image,
            )
            if ruff_res.timed_out:
                return _timeout_update(
                    stage_label="Ruff check",
                    pytest_output="",
                    ruff_output=_combine_output(ruff_res.stdout, ruff_res.stderr),
                    duration_ms=ruff_res.duration_ms,
                    exit_code=ruff_res.exit_code,
                )

            pytest_res = deps.sandbox.run_pytest(
                workspace_path=workspace_path,
                test_command=config.test_command,
                read_only=False,
                timeout_sec=config.budget.sandbox_timeout_sec,
                image=config.sandbox_image,
            )
        except SandboxInfraError as exc:
            _safe_reset_workspace(str(workspace_path), base_commit)
            latency_ms = int((time.monotonic() - node_start) * 1000)
            _emit(
                events,
                deps.event_sink,
                "patch_and_verify",
                "node_error",
                f"Docker sandbox unavailable during verification: {exc.message}",
                latency_ms=latency_ms,
            )
            return {
                "current_diff": "",
                "failed_node": "patch_and_verify",
                "last_error": AgentError(
                    node="patch_and_verify",
                    error_type=ErrorType.INFRA_DOCKER_UNAVAILABLE,
                    message=exc.message,
                    recoverable=True,
                ),
                "events": events,
            }

        ruff_output = _combine_output(ruff_res.stdout, ruff_res.stderr)
        pytest_output = _combine_output(pytest_res.stdout, pytest_res.stderr)
        total_duration_ms = ruff_res.duration_ms + pytest_res.duration_ms

        if pytest_res.timed_out:
            return _timeout_update(
                stage_label="Pytest execution",
                pytest_output=pytest_output,
                ruff_output=ruff_output,
                duration_ms=total_duration_ms,
                exit_code=pytest_res.exit_code,
            )

        new_hashes = [*attempted_hashes, validated.patch_hash]

        if ruff_res.exit_code == 0 and pytest_res.exit_code == 0:
            ver_res = VerificationResult(
                passed=True,
                pytest_output=pytest_output,
                ruff_output=ruff_output,
                duration_ms=total_duration_ms,
                exit_code=0,
                timed_out=False,
            )
            record = AttemptRecord(
                attempt=repair_attempt + 1,
                patch_hash=validated.patch_hash,
                summary=current_patch.summary,
                passed=True,
            )
            _emit(
                events,
                deps.event_sink,
                "patch_and_verify",
                "verification_passed",
                "Ruff and pytest verification passed; awaiting human approval.",
                latency_ms=int((time.monotonic() - node_start) * 1000),
            )
            return {
                "attempted_patch_hashes": new_hashes,
                "current_diff": validated.diff,
                "verification_result": ver_res,
                "attempt_history": [*attempt_history, record],
                "status": RunStatus.AWAITING_APPROVAL,
                "failed_node": None,
                "last_error": None,
                "events": events,
            }

        _safe_reset_workspace(str(workspace_path), base_commit)
        next_attempt = repair_attempt + 1
        failing_code = pytest_res.exit_code if pytest_res.exit_code != 0 else ruff_res.exit_code
        ver_res = VerificationResult(
            passed=False,
            pytest_output=pytest_output,
            ruff_output=ruff_output,
            duration_ms=total_duration_ms,
            exit_code=failing_code,
            timed_out=False,
        )
        failure_summary = (
            f"ruff exit {ruff_res.exit_code}, pytest exit {pytest_res.exit_code}"
        )
        record = AttemptRecord(
            attempt=next_attempt,
            patch_hash=validated.patch_hash,
            summary=current_patch.summary,
            passed=False,
            error=failure_summary,
        )
        _emit(
            events,
            deps.event_sink,
            "patch_and_verify",
            "verification_failed",
            f"Verification failed ({failure_summary}).",
            latency_ms=int((time.monotonic() - node_start) * 1000),
        )
        return {
            "attempted_patch_hashes": new_hashes,
            "current_diff": validated.diff,
            "repair_attempt": next_attempt,
            "verification_result": ver_res,
            "attempt_history": [*attempt_history, record],
            "failed_node": "patch_and_verify",
            "last_error": AgentError(
                node="patch_and_verify",
                error_type=ErrorType.VERIFICATION_FAILED,
                message=f"Verification failed: {failure_summary}",
                recoverable=True,
                details={
                    "ruff_exit_code": ruff_res.exit_code,
                    "pytest_exit_code": pytest_res.exit_code,
                },
            ),
            "events": events,
        }

    def human_gate(state: PipelineState) -> Command[_HUMAN_GATE_DESTINATIONS]:
        raw_decision = interrupt(
            {
                "status": state["status"],
                "run_id": state["run_id"],
                "diff": state.get("current_diff", ""),
                "failed_node": state.get("failed_node"),
            }
        )
        action = _coerce_human_action(raw_decision)
        config = state["config"]
        revision_round = state.get("revision_round", 0)

        validate_human_action(
            status=state["status"],
            action=action,
            revision_round=revision_round,
            max_revision_rounds=config.budget.max_revision_rounds,
        )

        events = list(state.get("events") or [])

        if action.action == HumanActionType.APPROVE:
            _emit(
                events,
                deps.event_sink,
                "human_gate",
                "human_decision",
                "Operator approved verified patch.",
            )
            return Command(
                goto="finalize_export",
                update={
                    "human_decision": action,
                    "events": events,
                },
            )

        if action.action == HumanActionType.REJECT:
            _safe_reset_workspace(state.get("workspace_path"), state.get("base_commit"))
            _emit(
                events,
                deps.event_sink,
                "human_gate",
                "human_decision",
                "Operator rejected run; workspace reset and run closed.",
            )
            return Command(
                goto=END,
                update={
                    "human_decision": action,
                    "status": RunStatus.REJECTED,
                    "events": events,
                },
            )

        if action.action == HumanActionType.REVISE:
            tokens_used = state.get("tokens_used", 0)
            updated_config = config
            if tokens_used >= config.budget.max_total_tokens:
                extended_budget = config.budget.model_copy(
                    update={"max_total_tokens": config.budget.max_total_tokens + 20000}
                )
                updated_config = config.model_copy(update={"budget": extended_budget})

            _safe_reset_workspace(state.get("workspace_path"), state.get("base_commit"))
            next_round = revision_round + 1
            _emit(
                events,
                deps.event_sink,
                "human_gate",
                "human_decision",
                f"Operator requested revision round {next_round}; routing to coder_agent.",
            )
            return Command(
                goto="coder_agent",
                update={
                    "config": updated_config,
                    "revision_round": next_round,
                    "repair_attempt": 0,
                    "attempted_patch_hashes": [],
                    "human_feedback": action.feedback,
                    "human_decision": action,
                    "status": RunStatus.RUNNING,
                    "last_error": None,
                    "failed_node": None,
                    "current_diff": "",
                    "verification_result": None,
                    "events": events,
                },
            )

        # HumanActionType.RETRY_FROM_CHECKPOINT
        target_node = state.get("failed_node")
        if target_node not in (
            "triage_agent",
            "planner_agent",
            "coder_agent",
            "patch_and_verify",
        ):
            raise InvalidHumanActionError(
                f"Cannot retry from checkpoint: invalid failed_node {target_node!r}."
            )

        _emit(
            events,
            deps.event_sink,
            "human_gate",
            "human_decision",
            f"Operator requested checkpoint retry from {target_node}.",
        )
        return Command(
            goto=target_node,
            update={
                "infra_retry_count": 0,
                "status": RunStatus.RUNNING,
                "last_error": None,
                "failed_node": None,
                "human_decision": action,
                "events": events,
            },
        )

    def finalize_export(state: PipelineState) -> dict[str, Any]:
        node_start = time.monotonic()
        config = state["config"]
        run_id = state["run_id"]
        workspace_path = Path(state["workspace_path"])
        human_decision = state.get("human_decision")
        create_branch = bool(human_decision.create_branch) if human_decision else False
        events = list(state.get("events") or [])

        try:
            export_res = export_verified_patch(
                source_repo=Path(config.repo_path),
                workspace_path=workspace_path,
                run_dir=deps.runs_root / run_id,
                run_id=run_id,
                create_branch=create_branch,
            )
        except WorkspaceError as exc:
            latency_ms = int((time.monotonic() - node_start) * 1000)
            msg = f"Verified export failed: {exc}"
            _emit(
                events,
                deps.event_sink,
                "finalize_export",
                "node_error",
                msg,
                latency_ms=latency_ms,
            )
            return {
                "status": RunStatus.ESCALATED_HUMAN,
                "failed_node": "finalize_export",
                "last_error": AgentError(
                    node="finalize_export",
                    error_type=exc.error_type,
                    message=msg,
                    recoverable=False,
                ),
                "events": events,
            }

        latency_ms = int((time.monotonic() - node_start) * 1000)
        _emit(
            events,
            deps.event_sink,
            "finalize_export",
            "node_exit",
            f"Exported verified patch to {export_res.patch_path}.",
            latency_ms=latency_ms,
        )
        return {
            "status": RunStatus.APPROVED,
            "export_patch_path": str(export_res.patch_path),
            "export_branch_name": export_res.branch_name,
            "failed_node": None,
            "last_error": None,
            "events": events,
        }

    return {
        "prepare_workspace": prepare_workspace,
        "triage_agent": triage_agent,
        "planner_agent": planner_agent,
        "coder_agent": coder_agent,
        "patch_and_verify": patch_and_verify,
        "human_gate": human_gate,
        "finalize_export": finalize_export,
    }
