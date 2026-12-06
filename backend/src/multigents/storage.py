"""Persistent run, event and benchmark storage repositories for MultiGents."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import uuid4

import psycopg
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field

from multigents.schemas import (
    AgentError,
    AttemptRecord,
    ErrorType,
    FixPlan,
    HumanAction,
    HumanActionType,
    PatchProposal,
    RunBudget,
    RunConfig,
    RunStatus,
    SearchReplaceEdit,
    TraceEvent,
    TriageReport,
    VerificationResult,
)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format with trailing Z."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class RunRecord(BaseModel):
    """Persistent summary and state snapshot for a single pipeline run."""

    run_id: str
    thread_id: str
    status: RunStatus
    config: RunConfig
    model: str
    created_at: str
    updated_at: str
    triage_report: TriageReport | None = None
    plan: FixPlan | None = None
    current_diff: str = ""
    verification_result: VerificationResult | None = None
    last_error: AgentError | None = None
    failed_node: str | None = None
    repair_attempt: int = 0
    revision_round: int = 0
    tokens_used: int = 0
    attempt_history: list[AttemptRecord] = Field(default_factory=list)
    export_patch_path: str | None = None
    export_branch_name: str | None = None
    duration_ms: int = 0


ALLOWED_MSGPACK_MODULES = (
    RunStatus,
    ErrorType,
    HumanActionType,
    AgentError,
    RunBudget,
    RunConfig,
    TriageReport,
    FixPlan,
    SearchReplaceEdit,
    PatchProposal,
    VerificationResult,
    HumanAction,
    AttemptRecord,
    TraceEvent,
    RunRecord,
)


def build_checkpoint_serializer() -> JsonPlusSerializer:
    """Create a JsonPlusSerializer explicitly allowing all MultiGents schema models."""
    return JsonPlusSerializer(allowed_msgpack_modules=ALLOWED_MSGPACK_MODULES)


class RunRepository(Protocol):
    """Async repository interface for run metadata, trace events and benchmarks."""

    async def init_schema(self) -> None:
        """Initialise backing tables or indexes if required."""
        ...

    async def create_run(self, record: RunRecord) -> None:
        """Persist a newly created RunRecord."""
        ...

    async def get_run(self, run_id: str) -> RunRecord | None:
        """Fetch a RunRecord by run_id or return None if absent."""
        ...

    async def list_runs(self, limit: int = 50) -> list[RunRecord]:
        """Return recent RunRecords ordered newest first."""
        ...

    async def update_run(self, record: RunRecord) -> None:
        """Persist updates to an existing RunRecord."""
        ...

    async def append_event(self, run_id: str, event: TraceEvent) -> None:
        """Append a TraceEvent to the ordered audit log for run_id."""
        ...

    async def list_events(self, run_id: str) -> list[TraceEvent]:
        """Return all TraceEvents for run_id in chronological order."""
        ...

    async def save_benchmark_run(self, payload: dict[str, Any]) -> None:
        """Persist a benchmark evaluation summary payload."""
        ...

    async def check_health(self) -> tuple[bool, str]:
        """Verify storage connectivity and return status plus diagnostic message."""
        ...


class InMemoryRunRepository:
    """Thread-safe in-process RunRepository used for fast unit and API testing."""

    def __init__(self) -> None:
        self._runs: dict[str, RunRecord] = {}
        self._events: dict[str, list[TraceEvent]] = {}
        self._benchmark_runs: list[dict[str, Any]] = []

    async def init_schema(self) -> None:
        """No-op schema initialisation for in-memory storage."""

    async def create_run(self, record: RunRecord) -> None:
        """Store a deep copy of a new RunRecord."""
        if record.run_id in self._runs:
            raise ValueError(f"Run {record.run_id!r} already exists.")
        self._runs[record.run_id] = record.model_copy(deep=True)
        self._events.setdefault(record.run_id, [])

    async def get_run(self, run_id: str) -> RunRecord | None:
        """Return a deep copy of RunRecord if present."""
        record = self._runs.get(run_id)
        return record.model_copy(deep=True) if record is not None else None

    async def list_runs(self, limit: int = 50) -> list[RunRecord]:
        """Return deep copies of RunRecords ordered newest first."""
        if limit <= 0:
            return []
        ordered = sorted(
            enumerate(self._runs.values()),
            key=lambda item: (item[1].created_at, item[0]),
            reverse=True,
        )
        return [record.model_copy(deep=True) for _, record in ordered[:limit]]

    async def update_run(self, record: RunRecord) -> None:
        """Replace stored RunRecord for an existing run_id."""
        if record.run_id not in self._runs:
            raise KeyError(f"Run {record.run_id!r} not found.")
        self._runs[record.run_id] = record.model_copy(deep=True)

    async def append_event(self, run_id: str, event: TraceEvent) -> None:
        """Append a TraceEvent copy to the run event list."""
        self._events.setdefault(run_id, []).append(event.model_copy(deep=True))

    async def list_events(self, run_id: str) -> list[TraceEvent]:
        """Return deep copies of all stored TraceEvents for run_id."""
        return [event.model_copy(deep=True) for event in self._events.get(run_id, [])]

    async def save_benchmark_run(self, payload: dict[str, Any]) -> None:
        """Store a copy of benchmark evaluation output in memory."""
        self._benchmark_runs.append(dict(payload))

    async def check_health(self) -> tuple[bool, str]:
        """Report healthy status for the in-memory repository."""
        return True, "ok (in-memory)"


_DDL_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS runs (
        run_id TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL,
        status TEXT NOT NULL,
        config JSONB NOT NULL,
        model TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        triage_report JSONB,
        plan JSONB,
        current_diff TEXT NOT NULL DEFAULT '',
        verification_result JSONB,
        last_error JSONB,
        failed_node TEXT,
        repair_attempt INTEGER NOT NULL DEFAULT 0,
        revision_round INTEGER NOT NULL DEFAULT 0,
        tokens_used INTEGER NOT NULL DEFAULT 0,
        attempt_history JSONB NOT NULL DEFAULT '[]'::jsonb,
        export_patch_path TEXT,
        export_branch_name TEXT,
        duration_ms INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_runs_created_at ON runs (created_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS run_events (
        id BIGSERIAL PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
        node TEXT NOT NULL,
        event_type TEXT NOT NULL,
        message TEXT NOT NULL,
        timestamp TEXT NOT NULL,
        latency_ms INTEGER NOT NULL DEFAULT 0,
        tokens_delta INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_run_events_run_id_id ON run_events (run_id, id)",
    """
    CREATE TABLE IF NOT EXISTS benchmark_runs (
        id BIGSERIAL PRIMARY KEY,
        benchmark_id TEXT NOT NULL,
        model TEXT,
        payload JSONB NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
)


_RUN_COLUMNS = (
    "run_id, thread_id, status, config, model, created_at, updated_at, "
    "triage_report, plan, current_diff, verification_result, last_error, "
    "failed_node, repair_attempt, revision_round, tokens_used, "
    "attempt_history, export_patch_path, export_branch_name, duration_ms"
)


def _jsonb_or_none(model: BaseModel | None) -> Jsonb | None:
    """Serialise an optional Pydantic model into a psycopg Jsonb wrapper."""
    if model is None:
        return None
    return Jsonb(model.model_dump(mode="json"))


def _mutable_run_fields(record: RunRecord) -> tuple[Any, ...]:
    """Return ordered mutable column parameters shared by insert and update statements."""
    return (
        record.status.value,
        Jsonb(record.config.model_dump(mode="json")),
        record.updated_at,
        _jsonb_or_none(record.triage_report),
        _jsonb_or_none(record.plan),
        record.current_diff,
        _jsonb_or_none(record.verification_result),
        _jsonb_or_none(record.last_error),
        record.failed_node,
        record.repair_attempt,
        record.revision_round,
        record.tokens_used,
        Jsonb([item.model_dump(mode="json") for item in record.attempt_history]),
        record.export_patch_path,
        record.export_branch_name,
        record.duration_ms,
    )


class PostgresRunRepository:
    """Async PostgreSQL repository backed by psycopg connection pooling."""

    def __init__(
        self,
        dsn: str | None = None,
        pool: AsyncConnectionPool[Any] | None = None,
    ) -> None:
        if dsn is None and pool is None:
            raise ValueError("Either dsn or pool must be provided to PostgresRunRepository.")
        self._dsn = dsn
        if pool is not None:
            self._pool = pool
            self._owns_pool = False
        else:
            assert dsn is not None
            self._pool = AsyncConnectionPool(
                conninfo=dsn,
                open=False,
                min_size=1,
                max_size=10,
                kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
            )
            self._owns_pool = True

    async def open(self) -> None:
        """Open the managed connection pool if not already open."""
        if self._pool.closed:
            await self._pool.open(wait=True, timeout=10.0)

    async def close(self) -> None:
        """Close the managed connection pool when owned by this repository."""
        if self._owns_pool and not self._pool.closed:
            await self._pool.close()

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[Any]:
        await self.open()
        async with self._pool.connection() as conn:
            yield conn

    async def init_schema(self) -> None:
        """Create runs, run_events and benchmark_runs tables and indexes if absent."""
        async with self._connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                for ddl in _DDL_STATEMENTS:
                    await cur.execute(ddl)

    async def create_run(self, record: RunRecord) -> None:
        """Insert a new RunRecord row into runs."""
        sql = f"""
            INSERT INTO runs ({_RUN_COLUMNS}) VALUES (
                %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s
            )
        """
        mutable = _mutable_run_fields(record)
        # Reorder to match _RUN_COLUMNS: immutable prefix + status/config + model/created_at + rest
        params = (
            record.run_id,
            record.thread_id,
            mutable[0],
            mutable[1],
            record.model,
            record.created_at,
            *mutable[2:],
        )
        async with self._connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(sql, params)

    async def get_run(self, run_id: str) -> RunRecord | None:
        """Select a RunRecord row by run_id or return None."""
        sql = f"SELECT {_RUN_COLUMNS} FROM runs WHERE run_id = %s"
        async with self._connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(sql, (run_id,))
                row = await cur.fetchone()
        if row is None:
            return None
        return RunRecord.model_validate(row)

    async def list_runs(self, limit: int = 50) -> list[RunRecord]:
        """Return RunRecords ordered by created_at descending."""
        if limit <= 0:
            return []
        sql = f"SELECT {_RUN_COLUMNS} FROM runs ORDER BY created_at DESC LIMIT %s"
        async with self._connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(sql, (limit,))
                rows = await cur.fetchall()
        return [RunRecord.model_validate(row) for row in rows]

    async def update_run(self, record: RunRecord) -> None:
        """Update mutable columns on an existing runs row."""
        sql = """
            UPDATE runs SET
                status = %s,
                config = %s,
                updated_at = %s,
                triage_report = %s,
                plan = %s,
                current_diff = %s,
                verification_result = %s,
                last_error = %s,
                failed_node = %s,
                repair_attempt = %s,
                revision_round = %s,
                tokens_used = %s,
                attempt_history = %s,
                export_patch_path = %s,
                export_branch_name = %s,
                duration_ms = %s
            WHERE run_id = %s
        """
        params = (*_mutable_run_fields(record), record.run_id)
        async with self._connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(sql, params)

    async def append_event(self, run_id: str, event: TraceEvent) -> None:
        """Insert a TraceEvent into run_events."""
        sql = """
            INSERT INTO run_events (
                run_id, node, event_type, message, timestamp, latency_ms, tokens_delta
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
        """
        params = (
            run_id,
            event.node,
            event.event_type,
            event.message,
            event.timestamp,
            event.latency_ms,
            event.tokens_delta,
        )
        async with self._connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(sql, params)

    async def list_events(self, run_id: str) -> list[TraceEvent]:
        """Select ordered TraceEvents for run_id."""
        sql = """
            SELECT node, event_type, message, timestamp, latency_ms, tokens_delta
            FROM run_events WHERE run_id = %s ORDER BY id ASC
        """
        async with self._connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(sql, (run_id,))
                rows = await cur.fetchall()
        return [TraceEvent.model_validate(row) for row in rows]

    async def save_benchmark_run(self, payload: dict[str, Any]) -> None:
        """Insert a benchmark evaluation record into benchmark_runs."""
        benchmark_id = str(payload.get("benchmark_id") or payload.get("run_id") or uuid4().hex)
        model = payload.get("model")
        created_at = str(payload.get("created_at") or utc_now_iso())
        sql = """
            INSERT INTO benchmark_runs (benchmark_id, model, payload, created_at)
            VALUES (%s, %s, %s, %s)
        """
        async with self._connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    sql,
                    (benchmark_id, model, Jsonb(payload), created_at),
                )

    async def check_health(self) -> tuple[bool, str]:
        """Run a lightweight SELECT 1 probe against PostgreSQL."""
        try:
            if not self._pool.closed:
                async with self._pool.connection(timeout=3.0) as conn:
                    async with conn.cursor(row_factory=dict_row) as cur:
                        await cur.execute("SELECT 1")
                return True, "ok (postgres)"

            if self._dsn is not None:
                async with await psycopg.AsyncConnection.connect(
                    self._dsn, connect_timeout=3
                ) as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("SELECT 1")
                return True, "ok (postgres)"

            return False, "postgres pool is closed"
        except Exception as exc:
            return False, str(exc)
