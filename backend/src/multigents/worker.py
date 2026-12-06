"""Sequential concurrency-1 run worker, decision lock manager and SSE event bus."""

import asyncio
import logging
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command

from multigents.graph import (
    GraphDeps,
    InvalidHumanActionError,
    build_graph,
    validate_human_action,
)
from multigents.llm import LLMClient
from multigents.sandbox import SandboxRunner
from multigents.schemas import (
    AgentError,
    ErrorType,
    HumanAction,
    HumanActionType,
    RunConfig,
    RunStatus,
    TraceEvent,
)
from multigents.storage import RunRecord, RunRepository, utc_now_iso


class DecisionConflictError(Exception):
    """Raised when a decision conflicts with current run status, lock or revision budget."""


class RunNotFoundError(Exception):
    """Raised when a requested run_id does not exist in persistent storage."""


logger = logging.getLogger(__name__)


def _merge_record_from_state(
    record: RunRecord,
    state: Mapping[str, Any],
    duration_ms: int,
) -> RunRecord:
    """Project updated LangGraph state fields back onto a persistent RunRecord."""
    raw_status = state.get("status", record.status)
    status = raw_status if isinstance(raw_status, RunStatus) else RunStatus(raw_status)
    return record.model_copy(
        update={
            "status": status,
            "config": state.get("config", record.config),
            "updated_at": utc_now_iso(),
            "triage_report": state.get("triage_report"),
            "plan": state.get("plan"),
            "current_diff": state.get("current_diff", ""),
            "verification_result": state.get("verification_result"),
            "last_error": state.get("last_error"),
            "failed_node": state.get("failed_node"),
            "repair_attempt": state.get("repair_attempt", 0),
            "revision_round": state.get("revision_round", 0),
            "tokens_used": state.get("tokens_used", 0),
            "attempt_history": list(state.get("attempt_history") or []),
            "export_patch_path": state.get("export_patch_path"),
            "export_branch_name": state.get("export_branch_name"),
            "duration_ms": duration_ms,
        }
    )


class SequentialRunWorker:
    """Executes queued runs sequentially (concurrency 1) and manages HITL resume & SSE streams."""

    def __init__(
        self,
        repo: RunRepository,
        checkpointer: BaseCheckpointSaver | None,
        llm: LLMClient,
        sandbox: SandboxRunner,
        runs_root: Path,
        model_name: str = "qwen2.5:7b",
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._repo = repo
        self._checkpointer = checkpointer
        self._llm = llm
        self._sandbox = sandbox
        self._runs_root = Path(runs_root)
        self._model_name = model_name
        self._sleep_fn = sleep_fn

        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._consumer_task: asyncio.Task[None] | None = None
        self._exec_lock = asyncio.Lock()
        self._decision_locks: dict[str, asyncio.Lock] = {}
        self._in_flight_decisions: set[str] = set()
        self._active_run_ids: set[str] = set()
        self._subscribers: dict[str, set[asyncio.Queue[TraceEvent | None]]] = {}
        self._event_locks: dict[str, asyncio.Lock] = {}
        self._pending_events: dict[str, deque[TraceEvent]] = {}
        self._flush_tasks: dict[str, asyncio.Task[None]] = {}
        self._idle_condition: asyncio.Condition | None = None

    def set_checkpointer(self, checkpointer: BaseCheckpointSaver) -> None:
        """Bind or replace the LangGraph checkpointer once an event loop is active."""
        self._checkpointer = checkpointer

    def _require_checkpointer(self) -> BaseCheckpointSaver:
        if self._checkpointer is None:
            raise RuntimeError("SequentialRunWorker checkpointer has not been configured.")
        return self._checkpointer

    def _get_idle_condition(self) -> asyncio.Condition:
        if self._idle_condition is None:
            self._idle_condition = asyncio.Condition()
        return self._idle_condition

    async def _notify_if_idle(self) -> None:
        cond = self._get_idle_condition()
        async with cond:
            cond.notify_all()

    async def start(self) -> None:
        """Start the single background queue consumer coroutine if not already running."""
        if self._consumer_task is None or self._consumer_task.done():
            self._consumer_task = asyncio.create_task(
                self._consume_loop(),
                name="multigents-sequential-worker",
            )

    async def shutdown(self) -> None:
        """Cancel the background consumer, drain pending event flushes and close streams."""
        if self._consumer_task is not None and not self._consumer_task.done():
            self._consumer_task.cancel()
            try:
                await self._consumer_task
            except asyncio.CancelledError:
                pass
        self._consumer_task = None

        for task in list(self._flush_tasks.values()):
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._flush_tasks.clear()

        for run_id, sub_set in list(self._subscribers.items()):
            for sub_q in list(sub_set):
                sub_q.put_nowait(None)
            self._subscribers.pop(run_id, None)

    async def enqueue(self, run_id: str, config: RunConfig) -> RunRecord:
        """Persist a new QUEUED RunRecord and place it on the sequential execution queue."""
        now = utc_now_iso()
        record = RunRecord(
            run_id=run_id,
            thread_id=f"thread-{run_id}",
            status=RunStatus.QUEUED,
            config=config,
            model=self._model_name,
            created_at=now,
            updated_at=now,
        )
        await self._repo.create_run(record)
        self._queue.put_nowait(run_id)
        return record

    async def wait_idle(self) -> None:
        """Wait until the queue is drained and no run or decision resume is executing."""
        await self._queue.join()
        cond = self._get_idle_condition()
        async with cond:
            await cond.wait_for(
                lambda: (
                    self._queue.empty()
                    and not self._active_run_ids
                    and not self._in_flight_decisions
                )
            )

    def _make_event_sink(
        self,
        run_id: str,
        loop: asyncio.AbstractEventLoop,
        loop_tid: int,
    ) -> Callable[[TraceEvent], None]:
        def _publish_on_loop(event: TraceEvent) -> None:
            self._pending_events.setdefault(run_id, deque()).append(event)
            task = self._flush_tasks.get(run_id)
            if task is None or task.done():
                self._flush_tasks[run_id] = loop.create_task(self._drain_events(run_id))

        def _sink(event: TraceEvent) -> None:
            if threading.get_ident() == loop_tid:
                _publish_on_loop(event)
            else:
                loop.call_soon_threadsafe(_publish_on_loop, event)

        return _sink

    async def _drain_events(self, run_id: str) -> None:
        event_lock = self._event_locks.setdefault(run_id, asyncio.Lock())
        pending = self._pending_events.setdefault(run_id, deque())
        while pending:
            event = pending.popleft()
            async with event_lock:
                await self._repo.append_event(run_id, event)
                for sub_q in list(self._subscribers.get(run_id, ())):
                    sub_q.put_nowait(event)

    async def _flush_events(self, run_id: str) -> None:
        while True:
            task = self._flush_tasks.get(run_id)
            if task is not None and not task.done():
                await task
            pending = self._pending_events.get(run_id)
            if not pending:
                break
            await self._drain_events(run_id)

    async def _finish_stream_round(self, run_id: str) -> None:
        event_lock = self._event_locks.setdefault(run_id, asyncio.Lock())
        async with event_lock:
            self._active_run_ids.discard(run_id)
            for sub_q in list(self._subscribers.get(run_id, ())):
                sub_q.put_nowait(None)

    def _build_run_graph(self, run_id: str) -> Any:
        loop = asyncio.get_running_loop()
        sink = self._make_event_sink(run_id, loop, threading.get_ident())
        deps = GraphDeps(
            llm=self._llm,
            sandbox=self._sandbox,
            runs_root=self._runs_root,
            sleep_fn=self._sleep_fn,
            event_sink=sink,
        )
        return build_graph(deps, self._require_checkpointer())

    async def _consume_loop(self) -> None:
        while True:
            run_id = await self._queue.get()
            try:
                await self._execute_queued_run(run_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unhandled error while executing queued run %s", run_id)
            finally:
                self._queue.task_done()
                await self._notify_if_idle()

    async def _record_unexpected_failure(
        self,
        record: RunRecord,
        exc: Exception,
        elapsed_ms: int,
    ) -> RunRecord:
        err_event = TraceEvent(
            node="worker",
            event_type="node_error",
            message=f"Unexpected worker failure: {exc}",
            timestamp=utc_now_iso(),
        )
        self._pending_events.setdefault(record.run_id, deque()).append(err_event)
        await self._flush_events(record.run_id)
        failed_record = record.model_copy(
            update={
                "status": RunStatus.ESCALATED_HUMAN,
                "failed_node": "worker",
                "last_error": AgentError(
                    node="worker",
                    error_type=ErrorType.WORKSPACE_ERROR,
                    message=str(exc),
                    recoverable=False,
                ),
                "updated_at": utc_now_iso(),
                "duration_ms": elapsed_ms,
            }
        )
        await self._repo.update_run(failed_record)
        return failed_record

    async def _execute_queued_run(self, run_id: str) -> None:
        record = await self._repo.get_run(run_id)
        if record is None:
            return

        async with self._exec_lock:
            event_lock = self._event_locks.setdefault(run_id, asyncio.Lock())
            async with event_lock:
                self._active_run_ids.add(run_id)

            started = time.monotonic()
            try:
                record = record.model_copy(
                    update={"status": RunStatus.RUNNING, "updated_at": utc_now_iso()}
                )
                await self._repo.update_run(record)
                started = time.monotonic()
                graph = self._build_run_graph(run_id)
                state = await graph.ainvoke(
                    {
                        "run_id": record.run_id,
                        "thread_id": record.thread_id,
                        "config": record.config,
                    },
                    config={"configurable": {"thread_id": record.thread_id}},
                )
                elapsed_ms = int((time.monotonic() - started) * 1000)
                await self._flush_events(run_id)
                updated = _merge_record_from_state(record, state, elapsed_ms)
                await self._repo.update_run(updated)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                await self._record_unexpected_failure(record, exc, elapsed_ms)
            finally:
                await self._finish_stream_round(run_id)

    async def submit_decision(self, run_id: str, action: HumanAction) -> RunRecord:
        """Validate and apply a human decision with strict per-run_id duplicate locking."""
        lock = self._decision_locks.setdefault(run_id, asyncio.Lock())
        if lock.locked() or run_id in self._in_flight_decisions:
            raise DecisionConflictError(f"A decision for run {run_id!r} is already in progress.")

        async with lock:
            if run_id in self._in_flight_decisions:
                raise DecisionConflictError(
                    f"A decision for run {run_id!r} is already in progress."
                )
            self._in_flight_decisions.add(run_id)
            try:
                record = await self._repo.get_run(run_id)
                if record is None:
                    raise RunNotFoundError(f"Run {run_id!r} not found.")
                if run_id in self._active_run_ids:
                    raise DecisionConflictError(f"Run {run_id!r} is currently executing.")

                try:
                    validate_human_action(
                        status=record.status,
                        action=action,
                        revision_round=record.revision_round,
                        max_revision_rounds=record.config.budget.max_revision_rounds,
                    )
                except InvalidHumanActionError as exc:
                    raise DecisionConflictError(str(exc)) from exc

                async with self._exec_lock:
                    event_lock = self._event_locks.setdefault(run_id, asyncio.Lock())
                    async with event_lock:
                        self._active_run_ids.add(run_id)

                    previous_status = record.status
                    base_duration_ms = record.duration_ms
                    started = time.monotonic()
                    try:
                        if action.action in (
                            HumanActionType.REVISE,
                            HumanActionType.RETRY_FROM_CHECKPOINT,
                        ):
                            record = record.model_copy(
                                update={"status": RunStatus.RUNNING, "updated_at": utc_now_iso()}
                            )
                            await self._repo.update_run(record)

                        started = time.monotonic()
                        graph = self._build_run_graph(run_id)
                        state = await graph.ainvoke(
                            Command(resume=action),
                            config={"configurable": {"thread_id": record.thread_id}},
                        )
                        elapsed_ms = int((time.monotonic() - started) * 1000)
                        await self._flush_events(run_id)
                        updated = _merge_record_from_state(
                            record,
                            state,
                            base_duration_ms + elapsed_ms,
                        )
                        await self._repo.update_run(updated)
                        return updated
                    except InvalidHumanActionError as exc:
                        await self._flush_events(run_id)
                        record = record.model_copy(
                            update={"status": previous_status, "updated_at": utc_now_iso()}
                        )
                        await self._repo.update_run(record)
                        raise DecisionConflictError(str(exc)) from exc
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        elapsed_ms = int((time.monotonic() - started) * 1000)
                        await self._record_unexpected_failure(
                            record,
                            exc,
                            base_duration_ms + elapsed_ms,
                        )
                        raise
                    finally:
                        await self._finish_stream_round(run_id)
            finally:
                self._in_flight_decisions.discard(run_id)
                await self._notify_if_idle()

    async def subscribe(self, run_id: str) -> AsyncIterator[TraceEvent]:
        """Replay persisted events for run_id then stream live events until paused or terminal."""
        sub_q: asyncio.Queue[TraceEvent | None] = asyncio.Queue()
        event_lock = self._event_locks.setdefault(run_id, asyncio.Lock())
        sub_set = self._subscribers.setdefault(run_id, set())

        async with event_lock:
            record = await self._repo.get_run(run_id)
            if record is None:
                raise RunNotFoundError(f"Run {run_id!r} not found.")
            persisted = await self._repo.list_events(run_id)
            is_live = (run_id in self._active_run_ids) or (
                record.status in (RunStatus.QUEUED, RunStatus.RUNNING)
            )
            if is_live:
                sub_set.add(sub_q)

        try:
            for event in persisted:
                yield event
            if not is_live:
                return
            while True:
                item = await sub_q.get()
                if item is None:
                    break
                yield item
        finally:
            sub_set.discard(sub_q)
