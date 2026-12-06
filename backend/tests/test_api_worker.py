"""Tests for storage repositories, sequential worker queue, SSE streaming and FastAPI routes."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiosqlite
import httpx
import pytest
from conftest import FakeLLMClient, FakeSandboxRunner
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from multigents.api import create_app, create_default_app
from multigents.config import Settings
from multigents.graph import InvalidHumanActionError
from multigents.llm import LLMInfraError, LLMResponse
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
from multigents.storage import (
    ALLOWED_MSGPACK_MODULES,
    InMemoryRunRepository,
    PostgresRunRepository,
    RunRecord,
    build_checkpoint_serializer,
    utc_now_iso,
)
from multigents.worker import DecisionConflictError, SequentialRunWorker


class ConcurrencyTrackingFakeLLM(FakeLLMClient):
    """FakeLLMClient that tracks maximum simultaneous in-flight LLM calls."""

    def __init__(self, *args: Any, delay_sec: float = 0.02, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.delay_sec = delay_sec
        self.active_calls = 0
        self.max_concurrent_calls = 0

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Any,
        node_name: str,
    ) -> LLMResponse[Any]:
        self.active_calls += 1
        self.max_concurrent_calls = max(self.max_concurrent_calls, self.active_calls)
        try:
            await asyncio.sleep(self.delay_sec)
            return await super().generate_structured(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_model=response_model,
                node_name=node_name,
            )
        finally:
            self.active_calls -= 1


def _happy_responses() -> dict[str, list[Any]]:
    return {
        "triage_agent": [
            TriageReport(
                failing_tests=["tests/test_app.py::test_add"],
                implicated_files=["app.py"],
                symptom_summary="add() returns a - b instead of a + b",
            )
        ],
        "planner_agent": [
            FixPlan(
                root_cause="Wrong arithmetic operator in app.py add()",
                allowed_files=["app.py"],
                strategy="Replace subtraction with addition in add()",
                risk_level="low",
            )
        ],
        "coder_agent": [
            PatchProposal(
                summary="Fix add() operator to use addition",
                edits=[
                    SearchReplaceEdit(
                        file_path="app.py",
                        search_block="    return a - b",
                        replace_block="    return a + b",
                        rationale="Return sum of a and b",
                    )
                ],
            )
        ],
    }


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


def _extract_sse_frames(lines: list[str]) -> list[tuple[str, str]]:
    frames: list[tuple[str, str]] = []
    current_event = "message"
    for line in lines:
        if not line.strip():
            current_event = "message"
            continue
        if line.startswith("event:"):
            current_event = line[len("event:") :].strip()
        elif line.startswith("data:"):
            raw = line[len("data:") :].strip()
            frames.append((current_event, raw))
    return frames


def _extract_sse_events(lines: list[str]) -> list[TraceEvent]:
    events: list[TraceEvent] = []
    for event_name, raw in _extract_sse_frames(lines):
        if raw and event_name != "stream_end":
            events.append(TraceEvent.model_validate_json(raw))
    return events


async def test_api_run_lifecycle_sse_and_duplicate_decision_409(
    make_sample_git_repo: Path,
    fake_llm_happy: FakeLLMClient,
    fake_sandbox_fix_passes: FakeSandboxRunner,
    tmp_path: Path,
) -> None:
    """Verify full API lifecycle, SSE replay and 409 guard on concurrent decisions."""
    repo = InMemoryRunRepository()
    async with aiosqlite.connect(str(tmp_path / "cp.db")) as conn:
        cp = AsyncSqliteSaver(conn, serde=build_checkpoint_serializer())
        worker = SequentialRunWorker(
            repo=repo,
            checkpointer=cp,
            llm=fake_llm_happy,
            sandbox=fake_sandbox_fix_passes,
            runs_root=tmp_path / "runs",
        )
        await worker.start()
        app = create_app(
            Settings(_env_file=None),
            repo,
            worker,
            fake_sandbox_fix_passes,
            fake_llm_happy,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            r = await client.post(
                "/api/runs",
                json={"repo_path": str(make_sample_git_repo), "bug_report": "bug"},
            )
            assert r.status_code == 202
            body = r.json()
            assert body["status"] == "QUEUED"
            run_id = body["run_id"]

            await worker.wait_idle()

            runs_list = await client.get("/api/runs")
            assert runs_list.status_code == 200
            assert any(item["run_id"] == run_id for item in runs_list.json())

            detail_res = await client.get(f"/api/runs/{run_id}")
            assert detail_res.status_code == 200
            detail = detail_res.json()
            assert detail["status"] == "AWAITING_APPROVAL"
            assert "+    return a + b" in detail["current_diff"]
            assert len(detail["events"]) >= 5

            missing_res = await client.get("/api/runs/does-not-exist")
            assert missing_res.status_code == 404
            missing_stream = await client.get("/api/runs/does-not-exist/stream")
            assert missing_stream.status_code == 404

            async with client.stream("GET", f"/api/runs/{run_id}/stream") as sse_res:
                assert sse_res.status_code == 200
                lines = [line async for line in sse_res.aiter_lines()]
            streamed = _extract_sse_events(lines)
            assert len(streamed) == len(detail["events"])
            assert [ev.node for ev in streamed] == [ev["node"] for ev in detail["events"]]
            assert [ev.event_type for ev in streamed] == [
                ev["event_type"] for ev in detail["events"]
            ]

            # Concurrent duplicate APPROVE: one succeeds, second returns 409 Conflict.
            d1, d2 = await asyncio.gather(
                client.post(
                    f"/api/runs/{run_id}/decision",
                    json={"action": "APPROVE", "create_branch": True},
                ),
                client.post(
                    f"/api/runs/{run_id}/decision",
                    json={"action": "APPROVE", "create_branch": True},
                ),
            )
            assert sorted([d1.status_code, d2.status_code]) == [200, 409]
            approved_body = d1.json() if d1.status_code == 200 else d2.json()
            assert approved_body["status"] == "APPROVED"
            assert approved_body["export_branch_name"] == f"multigents/{run_id}"
            assert Path(approved_body["export_patch_path"]).exists()
        await worker.shutdown()


async def test_decision_rehydrates_after_worker_restart_and_queue_is_sequential(
    make_sample_git_repo: Path,
    fake_sandbox_fix_passes: FakeSandboxRunner,
    tmp_path: Path,
) -> None:
    """Verify sequential concurrency-1 execution, health check and restart rehydration."""
    repo = InMemoryRunRepository()
    cp_path = str(tmp_path / "cp_restart.db")
    llm = ConcurrencyTrackingFakeLLM(responses=_happy_responses(), delay_sec=0.03)

    async with aiosqlite.connect(cp_path) as conn1:
        cp1 = AsyncSqliteSaver(conn1, serde=build_checkpoint_serializer())
        w1 = SequentialRunWorker(
            repo=repo,
            checkpointer=cp1,
            llm=llm,
            sandbox=fake_sandbox_fix_passes,
            runs_root=tmp_path / "runs",
        )
        await w1.start()
        app1 = create_app(
            Settings(_env_file=None),
            repo,
            w1,
            fake_sandbox_fix_passes,
            llm,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app1),
            base_url="http://test",
        ) as client:
            r1 = await client.post(
                "/api/runs",
                json={"repo_path": str(make_sample_git_repo), "bug_report": "bug 1"},
            )
            r2 = await client.post(
                "/api/runs",
                json={"repo_path": str(make_sample_git_repo), "bug_report": "bug 2"},
            )
            assert r1.status_code == 202
            assert r2.status_code == 202
            run1_id = r1.json()["run_id"]
            run2_id = r2.json()["run_id"]

            await w1.wait_idle()
            assert llm.max_concurrent_calls == 1

            health = (await client.get("/api/health")).json()
            assert {"postgres", "docker", "ollama"} <= set(health.keys())
            assert health["postgres"]["ok"] is True
            assert health["docker"]["ok"] is True
            assert health["ollama"]["ok"] is True
        await w1.shutdown()

    # Simulated backend restart with brand-new SequentialRunWorker sharing repo and checkpointer.
    async with aiosqlite.connect(cp_path) as conn2:
        cp2 = AsyncSqliteSaver(conn2, serde=build_checkpoint_serializer())
        w2 = SequentialRunWorker(
            repo=repo,
            checkpointer=cp2,
            llm=llm,
            sandbox=fake_sandbox_fix_passes,
            runs_root=tmp_path / "runs",
        )
        await w2.start()
        app2 = create_app(
            Settings(_env_file=None),
            repo,
            w2,
            fake_sandbox_fix_passes,
            llm,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app2),
            base_url="http://test",
        ) as client:
            res = await client.post(f"/api/runs/{run1_id}/decision", json={"action": "APPROVE"})
            assert res.status_code == 200
            assert res.json()["status"] == "APPROVED"
            detail1 = (await client.get(f"/api/runs/{run1_id}")).json()
            assert detail1["status"] == "APPROVED"

            detail2 = (await client.get(f"/api/runs/{run2_id}")).json()
            assert detail2["status"] == "AWAITING_APPROVAL"
        await w2.shutdown()


async def test_paused_infra_error_rehydrates_after_restart(
    make_sample_git_repo: Path,
    fake_sandbox_fix_passes: FakeSandboxRunner,
    tmp_path: Path,
) -> None:
    """Verify PAUSED_INFRA_ERROR resumes cleanly from checkpoint after worker restart."""
    repo = InMemoryRunRepository()
    cp_path = str(tmp_path / "cp_infra.db")
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    llm_outage = FakeLLMClient(
        responses={
            "triage_agent": [_happy_responses()["triage_agent"][0]],
            "planner_agent": [
                LLMInfraError("Ollama down 1"),
                LLMInfraError("Ollama down 2"),
                LLMInfraError("Ollama down 3"),
                LLMInfraError("Ollama down 4"),
            ],
        }
    )

    async with aiosqlite.connect(cp_path) as conn1:
        cp1 = AsyncSqliteSaver(conn1, serde=build_checkpoint_serializer())
        w1 = SequentialRunWorker(
            repo=repo,
            checkpointer=cp1,
            llm=llm_outage,
            sandbox=fake_sandbox_fix_passes,
            runs_root=tmp_path / "runs",
            sleep_fn=fake_sleep,
        )
        await w1.start()
        app1 = create_app(Settings(_env_file=None), repo, w1, fake_sandbox_fix_passes, llm_outage)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app1),
            base_url="http://test",
        ) as client:
            r = await client.post(
                "/api/runs",
                json={"repo_path": str(make_sample_git_repo), "bug_report": "bug"},
            )
            assert r.status_code == 202
            run_id = r.json()["run_id"]
            await w1.wait_idle()
            paused = (await client.get(f"/api/runs/{run_id}")).json()
            assert paused["status"] == "PAUSED_INFRA_ERROR"
            assert paused["failed_node"] == "planner_agent"
            assert sleeps == [1.0, 2.0, 4.0]
        await w1.shutdown()

    llm_recovered = FakeLLMClient(
        responses={
            "planner_agent": [_happy_responses()["planner_agent"][0]],
            "coder_agent": [_happy_responses()["coder_agent"][0]],
        }
    )
    async with aiosqlite.connect(cp_path) as conn2:
        cp2 = AsyncSqliteSaver(conn2, serde=build_checkpoint_serializer())
        w2 = SequentialRunWorker(
            repo=repo,
            checkpointer=cp2,
            llm=llm_recovered,
            sandbox=fake_sandbox_fix_passes,
            runs_root=tmp_path / "runs",
            sleep_fn=fake_sleep,
        )
        await w2.start()
        app2 = create_app(
            Settings(_env_file=None),
            repo,
            w2,
            fake_sandbox_fix_passes,
            llm_recovered,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app2),
            base_url="http://test",
        ) as client:
            resumed = await client.post(
                f"/api/runs/{run_id}/decision",
                json={"action": "RETRY_FROM_CHECKPOINT"},
            )
            assert resumed.status_code == 200
            assert resumed.json()["status"] == "AWAITING_APPROVAL"
            assert sum(1 for c in llm_recovered.calls if c["node_name"] == "triage_agent") == 0
        await w2.shutdown()


async def test_invalid_decision_on_escalated_human_returns_409(
    make_sample_git_repo: Path,
    fake_sandbox_fix_passes: FakeSandboxRunner,
    tmp_path: Path,
) -> None:
    """Verify APPROVE on ESCALATED_HUMAN returns HTTP 409 without mutating state or repo."""
    repo = InMemoryRunRepository()
    llm_fail = FakeLLMClient(
        responses={
            "triage_agent": [_happy_responses()["triage_agent"][0]],
            "planner_agent": [_happy_responses()["planner_agent"][0]],
            "coder_agent": [
                _bad_patch("a * b", "Wrong 1"),
                _bad_patch("a / b", "Wrong 2"),
                _bad_patch("a ** b", "Wrong 3"),
            ],
        }
    )

    async with aiosqlite.connect(str(tmp_path / "cp_escalated.db")) as conn:
        cp = AsyncSqliteSaver(conn, serde=build_checkpoint_serializer())
        worker = SequentialRunWorker(
            repo=repo,
            checkpointer=cp,
            llm=llm_fail,
            sandbox=fake_sandbox_fix_passes,
            runs_root=tmp_path / "runs",
        )
        await worker.start()
        app = create_app(
            Settings(_env_file=None),
            repo,
            worker,
            fake_sandbox_fix_passes,
            llm_fail,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            r = await client.post(
                "/api/runs",
                json={"repo_path": str(make_sample_git_repo), "bug_report": "bug"},
            )
            run_id = r.json()["run_id"]
            await worker.wait_idle()

            before = (await client.get(f"/api/runs/{run_id}")).json()
            assert before["status"] == "ESCALATED_HUMAN"

            bad_approve = await client.post(
                f"/api/runs/{run_id}/decision",
                json={"action": "APPROVE", "create_branch": True},
            )
            assert bad_approve.status_code == 409

            after = (await client.get(f"/api/runs/{run_id}")).json()
            assert after["status"] == "ESCALATED_HUMAN"
            assert after["export_patch_path"] is None
            assert after["export_branch_name"] is None
            assert after["events"] == before["events"]
            assert not (tmp_path / "runs" / run_id / "verified.patch").exists()

            missing_decision = await client.post(
                "/api/runs/missing-run/decision",
                json={"action": "REJECT"},
            )
            assert missing_decision.status_code == 404
        await worker.shutdown()


async def test_live_sse_streaming_and_benchmarks_endpoint(
    make_sample_git_repo: Path,
    fake_sandbox_fix_passes: FakeSandboxRunner,
    tmp_path: Path,
) -> None:
    """Verify live SSE streaming during execution and /api/benchmarks metadata listing."""
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    (cases_dir / "case_01.json").write_text(
        json.dumps(
            {
                "case_id": "case_01",
                "category": "boundary",
                "title": "Addition sign error",
                "bug_report": "add(1, 2) returns -1",
                "expected_reproducible": True,
                "files": {"app.py": "def add(a, b):\n    return a - b\n"},
            }
        ),
        encoding="utf-8",
    )

    repo = InMemoryRunRepository()
    llm = ConcurrencyTrackingFakeLLM(responses=_happy_responses(), delay_sec=0.02)

    async with aiosqlite.connect(str(tmp_path / "cp_live.db")) as conn:
        cp = AsyncSqliteSaver(conn, serde=build_checkpoint_serializer())
        worker = SequentialRunWorker(
            repo=repo,
            checkpointer=cp,
            llm=llm,
            sandbox=fake_sandbox_fix_passes,
            runs_root=tmp_path / "runs",
        )
        await worker.start()
        app = create_app(
            Settings(_env_file=None),
            repo,
            worker,
            fake_sandbox_fix_passes,
            llm,
            cases_dir=cases_dir,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            bench_res = await client.get("/api/benchmarks")
            assert bench_res.status_code == 200
            bench_items = bench_res.json()
            assert len(bench_items) == 1
            assert bench_items[0]["case_id"] == "case_01"
            assert "files" not in bench_items[0]

            create_res = await client.post(
                "/api/runs",
                json={"repo_path": str(make_sample_git_repo), "bug_report": "live sse test"},
            )
            assert create_res.status_code == 202
            run_id = create_res.json()["run_id"]

            async with client.stream("GET", f"/api/runs/{run_id}/stream") as sse_res:
                assert sse_res.status_code == 200
                lines = [line async for line in sse_res.aiter_lines()]
            streamed = _extract_sse_events(lines)
            await worker.wait_idle()
            persisted = await repo.list_events(run_id)
            assert len(streamed) == len(persisted)
            assert [ev.node for ev in streamed] == [ev.node for ev in persisted]
        await worker.shutdown()

    app_empty_bench = create_app(
        Settings(_env_file=None),
        repo,
        worker,
        fake_sandbox_fix_passes,
        llm,
        cases_dir=None,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_empty_bench),
        base_url="http://test",
    ) as client:
        empty_res = await client.get("/api/benchmarks")
        assert empty_res.status_code == 200
        assert empty_res.json() == []


def test_checkpoint_serializer_allows_all_schema_types_in_strict_mode(tmp_path: Path) -> None:
    """Verify JsonPlusSerializer round-trips all schema models even without permissive fallback."""
    serde = JsonPlusSerializer(allowed_msgpack_modules=ALLOWED_MSGPACK_MODULES)
    record = RunRecord(
        run_id="run-1",
        thread_id="thread-run-1",
        status=RunStatus.AWAITING_APPROVAL,
        config=RunConfig(
            repo_path=str(tmp_path),
            bug_report="off by one",
            budget=RunBudget(),
        ),
        model="qwen2.5:7b",
        created_at="2026-12-06T00:00:00Z",
        updated_at="2026-12-06T00:00:01Z",
        triage_report=TriageReport(
            failing_tests=["tests/test_app.py::test_add"],
            implicated_files=["app.py"],
            symptom_summary="wrong sign",
        ),
        plan=FixPlan(
            root_cause="wrong operator",
            allowed_files=["app.py"],
            strategy="fix operator",
            risk_level="low",
        ),
        verification_result=VerificationResult(
            passed=True,
            pytest_output="1 passed",
            ruff_output="All checks passed!",
            duration_ms=15,
            exit_code=0,
        ),
        last_error=AgentError(
            node="coder_agent",
            error_type=ErrorType.SCHEMA_VIOLATION,
            message="example",
            recoverable=False,
        ),
        attempt_history=[
            AttemptRecord(attempt=1, patch_hash="abc", summary="try", passed=True)
        ],
    )
    payload = {
        "record": record,
        "action": HumanAction(action=HumanActionType.APPROVE, create_branch=True),
        "patch": _bad_patch("a + b", "sum"),
        "event": TraceEvent(
            node="triage_agent",
            event_type="node_exit",
            message="ok",
            timestamp="2026-12-06T00:00:00Z",
        ),
    }
    loaded = serde.loads_typed(serde.dumps_typed(payload))
    assert loaded["record"] == record
    assert loaded["action"].action == HumanActionType.APPROVE
    assert isinstance(loaded["patch"], PatchProposal)
    assert isinstance(loaded["event"], TraceEvent)


async def test_postgres_repository_sql_operations_and_health_with_fake_pool() -> None:
    """Verify PostgresRunRepository queries, JSONB round-trip and error-safe health checks."""
    executed: list[tuple[str, Any]] = []
    stored_runs: dict[str, dict[str, Any]] = {}
    stored_events: list[dict[str, Any]] = []
    stored_benchmarks: list[dict[str, Any]] = []

    class FakeCursor:
        def __init__(self) -> None:
            self._rows: list[dict[str, Any]] = []

        async def __aenter__(self) -> "FakeCursor":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def execute(self, query: str, params: Any = None) -> None:
            executed.append((query.strip(), params))
            q = " ".join(query.split())
            if q.startswith("INSERT INTO runs "):
                row = {
                    "run_id": params[0],
                    "thread_id": params[1],
                    "status": params[2],
                    "config": params[3].obj,
                    "model": params[4],
                    "created_at": params[5],
                    "updated_at": params[6],
                    "triage_report": params[7].obj if params[7] is not None else None,
                    "plan": params[8].obj if params[8] is not None else None,
                    "current_diff": params[9],
                    "verification_result": params[10].obj if params[10] is not None else None,
                    "last_error": params[11].obj if params[11] is not None else None,
                    "failed_node": params[12],
                    "repair_attempt": params[13],
                    "revision_round": params[14],
                    "tokens_used": params[15],
                    "attempt_history": params[16].obj,
                    "export_patch_path": params[17],
                    "export_branch_name": params[18],
                    "duration_ms": params[19],
                }
                stored_runs[params[0]] = row
            elif q.startswith("UPDATE runs SET "):
                row = stored_runs[params[-1]]
                row.update(
                    {
                        "status": params[0],
                        "config": params[1].obj,
                        "updated_at": params[2],
                        "triage_report": params[3].obj if params[3] is not None else None,
                        "plan": params[4].obj if params[4] is not None else None,
                        "current_diff": params[5],
                        "verification_result": params[6].obj if params[6] is not None else None,
                        "last_error": params[7].obj if params[7] is not None else None,
                        "failed_node": params[8],
                        "repair_attempt": params[9],
                        "revision_round": params[10],
                        "tokens_used": params[11],
                        "attempt_history": params[12].obj,
                        "export_patch_path": params[13],
                        "export_branch_name": params[14],
                        "duration_ms": params[15],
                    }
                )
            elif "FROM runs WHERE run_id = %s" in q:
                row = stored_runs.get(params[0])
                self._rows = [row] if row is not None else []
            elif "FROM runs ORDER BY created_at DESC" in q:
                rows = sorted(
                    stored_runs.values(),
                    key=lambda item: item["created_at"],
                    reverse=True,
                )
                self._rows = rows[: params[0]]
            elif q.startswith("INSERT INTO run_events "):
                stored_events.append(
                    {
                        "run_id": params[0],
                        "node": params[1],
                        "event_type": params[2],
                        "message": params[3],
                        "timestamp": params[4],
                        "latency_ms": params[5],
                        "tokens_delta": params[6],
                    }
                )
            elif "FROM run_events WHERE run_id = %s" in q:
                self._rows = [e for e in stored_events if e["run_id"] == params[0]]
            elif q.startswith("INSERT INTO benchmark_runs "):
                stored_benchmarks.append(
                    {
                        "benchmark_id": params[0],
                        "model": params[1],
                        "payload": params[2].obj,
                        "created_at": params[3],
                    }
                )
            elif q == "SELECT 1":
                self._rows = [{"?column?": 1}]

        async def fetchone(self) -> dict[str, Any] | None:
            return self._rows[0] if self._rows else None

        async def fetchall(self) -> list[dict[str, Any]]:
            return list(self._rows)

    class FakeConn:
        def cursor(self, row_factory: Any = None) -> FakeCursor:
            return FakeCursor()

    class FakePool:
        closed = False

        @asynccontextmanager
        async def connection(self, timeout: float | None = None) -> AsyncIterator[FakeConn]:
            yield FakeConn()

    pg_repo = PostgresRunRepository(pool=FakePool())  # type: ignore[arg-type]
    await pg_repo.init_schema()
    assert any("CREATE TABLE IF NOT EXISTS runs" in q for q, _ in executed)
    assert any("CREATE TABLE IF NOT EXISTS run_events" in q for q, _ in executed)
    assert any("CREATE TABLE IF NOT EXISTS benchmark_runs" in q for q, _ in executed)

    rec = RunRecord(
        run_id="pg-run-1",
        thread_id="thread-pg-run-1",
        status=RunStatus.QUEUED,
        config=RunConfig(repo_path=".", bug_report="bug"),
        model="qwen2.5:7b",
        created_at="2026-12-06T10:00:00Z",
        updated_at="2026-12-06T10:00:00Z",
    )
    await pg_repo.create_run(rec)
    fetched = await pg_repo.get_run("pg-run-1")
    assert fetched is not None
    assert fetched.status == RunStatus.QUEUED

    updated = rec.model_copy(update={"status": RunStatus.AWAITING_APPROVAL, "tokens_used": 120})
    await pg_repo.update_run(updated)
    listed = await pg_repo.list_runs(limit=10)
    assert len(listed) == 1
    assert listed[0].status == RunStatus.AWAITING_APPROVAL

    ev = TraceEvent(
        node="triage_agent",
        event_type="node_exit",
        message="done",
        timestamp="2026-12-06T10:00:01Z",
    )
    await pg_repo.append_event("pg-run-1", ev)
    events = await pg_repo.list_events("pg-run-1")
    assert events == [ev]

    await pg_repo.save_benchmark_run(
        {"benchmark_id": "b1", "model": "qwen2.5:7b", "pass_rate": 0.9}
    )
    assert len(stored_benchmarks) == 1

    ok, detail = await pg_repo.check_health()
    assert ok is True
    assert "ok" in detail.lower()

    failing_repo = PostgresRunRepository(dsn="postgresql://invalid:invalid@127.0.0.1:5999/none")
    bad_ok, bad_detail = await failing_repo.check_health()
    assert bad_ok is False
    assert bad_detail

    default_app = create_default_app()
    route_paths = {route.path for route in default_app.routes}
    assert {
        "/api/runs",
        "/api/runs/{run_id}",
        "/api/runs/{run_id}/stream",
        "/api/runs/{run_id}/decision",
        "/api/health",
        "/api/benchmarks",
    }.issubset(route_paths)


async def test_revise_duplicate_guard_revision_cap_reject_and_bad_command_422(
    make_sample_git_repo: Path,
    fake_sandbox_fix_passes: FakeSandboxRunner,
    tmp_path: Path,
) -> None:
    """Verify concurrent REVISE guard, max_revision_rounds 409, REJECT and 422 validation."""
    rev_patch = PatchProposal(
        summary="Revised fix",
        edits=[
            SearchReplaceEdit(
                file_path="app.py",
                search_block="    return a - b",
                replace_block="    return a + b  # revised",
                rationale="Add feedback comment",
            )
        ],
    )
    llm = ConcurrencyTrackingFakeLLM(
        responses={
            "triage_agent": [_happy_responses()["triage_agent"][0]],
            "planner_agent": [_happy_responses()["planner_agent"][0]],
            "coder_agent": [_happy_responses()["coder_agent"][0], rev_patch],
        },
        delay_sec=0.02,
    )
    repo = InMemoryRunRepository()
    async with aiosqlite.connect(str(tmp_path / "cp_revise.db")) as conn:
        cp = AsyncSqliteSaver(conn, serde=build_checkpoint_serializer())
        worker = SequentialRunWorker(
            repo=repo,
            checkpointer=cp,
            llm=llm,
            sandbox=fake_sandbox_fix_passes,
            runs_root=tmp_path / "runs",
        )
        await worker.start()
        app = create_app(Settings(_env_file=None), repo, worker, fake_sandbox_fix_passes, llm)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            bad_cmd = await client.post(
                "/api/runs",
                json={
                    "repo_path": str(make_sample_git_repo),
                    "bug_report": "bad cmd",
                    "test_command": "pytest && rm -rf /",
                },
            )
            assert bad_cmd.status_code == 422

            create_res = await client.post(
                "/api/runs",
                json={
                    "repo_path": str(make_sample_git_repo),
                    "bug_report": "revise flow",
                    "budget": {"max_revision_rounds": 1},
                },
            )
            assert create_res.status_code == 202
            run_id = create_res.json()["run_id"]
            await worker.wait_idle()

            # Concurrent duplicate REVISE: one proceeds (200), duplicate gets 409 Conflict.
            r1, r2 = await asyncio.gather(
                client.post(
                    f"/api/runs/{run_id}/decision",
                    json={"action": "REVISE", "feedback": "include comment"},
                ),
                client.post(
                    f"/api/runs/{run_id}/decision",
                    json={"action": "REVISE", "feedback": "duplicate click"},
                ),
            )
            assert sorted([r1.status_code, r2.status_code]) == [200, 409]
            revised = r1.json() if r1.status_code == 200 else r2.json()
            assert revised["status"] == "AWAITING_APPROVAL"
            assert revised["revision_round"] == 1
            assert "# revised" in revised["current_diff"]

            # Round 2 exceeds max_revision_rounds=1 -> 409 Conflict.
            over_cap = await client.post(
                f"/api/runs/{run_id}/decision",
                json={"action": "REVISE", "feedback": "one too many"},
            )
            assert over_cap.status_code == 409

            rejected = await client.post(
                f"/api/runs/{run_id}/decision",
                json={"action": "REJECT"},
            )
            assert rejected.status_code == 200
            assert rejected.json()["status"] == "REJECTED"
            assert rejected.json()["export_patch_path"] is None
        await worker.shutdown()


async def test_worker_consumer_survives_transient_repo_error_and_processes_next_run(
    make_sample_git_repo: Path,
    fake_llm_happy: FakeLLMClient,
    fake_sandbox_fix_passes: FakeSandboxRunner,
    tmp_path: Path,
) -> None:
    """Verify _consume_loop stays alive after transient repo errors and runs subsequent tasks."""

    class FlakyRunRepository(InMemoryRunRepository):
        def __init__(self) -> None:
            super().__init__()
            self._fail_once = True

        async def get_run(self, run_id: str) -> RunRecord | None:
            if self._fail_once and run_id == "run-flaky-1":
                self._fail_once = False
                raise RuntimeError("transient postgres read failure")
            return await super().get_run(run_id)

    repo = FlakyRunRepository()
    async with aiosqlite.connect(str(tmp_path / "cp_flaky.db")) as conn:
        cp = AsyncSqliteSaver(conn, serde=build_checkpoint_serializer())
        worker = SequentialRunWorker(
            repo=repo,
            checkpointer=cp,
            llm=fake_llm_happy,
            sandbox=fake_sandbox_fix_passes,
            runs_root=tmp_path / "runs",
        )
        await worker.start()
        cfg = RunConfig(repo_path=str(make_sample_git_repo), bug_report="flaky test")
        await worker.enqueue("run-flaky-1", cfg)
        await worker.enqueue("run-healthy-2", cfg)

        await asyncio.wait_for(worker.wait_idle(), timeout=10.0)

        run1 = await repo.get_run("run-flaky-1")
        run2 = await repo.get_run("run-healthy-2")
        assert run1 is not None and run1.status == RunStatus.QUEUED
        assert run2 is not None and run2.status == RunStatus.AWAITING_APPROVAL
        await worker.shutdown()


async def test_create_default_app_lifespan_closes_pool_on_shutdown_and_startup_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify create_default_app lifespan opens and closes AsyncConnectionPool in all paths."""
    import multigents.api as api_mod

    created_pools: list[Any] = []
    fail_init_schema = False

    class FakeLifecyclePool:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.closed = True
            self.open_calls = 0
            self.close_calls = 0
            created_pools.append(self)

        async def open(self, wait: bool = False, timeout: float = 30.0) -> None:
            self.open_calls += 1
            self.closed = False

        async def close(self) -> None:
            self.close_calls += 1
            self.closed = True

        @asynccontextmanager
        async def connection(self, timeout: float | None = None) -> AsyncIterator[Any]:
            raise AssertionError("FakeLifecyclePool.connection should not be called")
            yield None

    class FakeSaver:
        def __init__(self, conn: Any, serde: Any = None) -> None:
            self.conn = conn
            self.serde = serde
            self.setup_calls = 0

        async def setup(self) -> None:
            self.setup_calls += 1

    async def fake_init_schema(self: Any) -> None:
        if fail_init_schema:
            raise RuntimeError("schema init failed")

    monkeypatch.setattr(api_mod, "AsyncConnectionPool", FakeLifecyclePool)
    monkeypatch.setattr(api_mod, "AsyncPostgresSaver", FakeSaver)
    monkeypatch.setattr(api_mod.PostgresRunRepository, "init_schema", fake_init_schema)

    app_ok = api_mod.create_default_app()
    pool_ok = created_pools[-1]
    async with app_ok.router.lifespan_context(app_ok):
        assert pool_ok.open_calls == 1
        assert pool_ok.closed is False
    assert pool_ok.close_calls == 1
    assert pool_ok.closed is True

    fail_init_schema = True
    app_fail = api_mod.create_default_app()
    pool_fail = created_pools[-1]
    with pytest.raises(RuntimeError, match="schema init failed"):
        async with app_fail.router.lifespan_context(app_fail):
            pass
    assert pool_fail.open_calls == 1
    assert pool_fail.close_calls == 1
    assert pool_fail.closed is True


async def test_sse_stream_emits_stream_end_on_natural_completion(
    make_sample_git_repo: Path,
    fake_llm_happy: FakeLLMClient,
    fake_sandbox_fix_passes: FakeSandboxRunner,
    tmp_path: Path,
) -> None:
    """Verify SSE endpoint emits a final stream_end event when subscribe finishes naturally."""
    repo = InMemoryRunRepository()
    async with aiosqlite.connect(str(tmp_path / "cp_sse_end.db")) as conn:
        cp = AsyncSqliteSaver(conn, serde=build_checkpoint_serializer())
        worker = SequentialRunWorker(
            repo=repo,
            checkpointer=cp,
            llm=fake_llm_happy,
            sandbox=fake_sandbox_fix_passes,
            runs_root=tmp_path / "runs",
        )
        await worker.start()
        app = create_app(
            Settings(_env_file=None, data_dir=tmp_path / "data"),
            repo,
            worker,
            fake_sandbox_fix_passes,
            fake_llm_happy,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            r = await client.post(
                "/api/runs",
                json={"repo_path": str(make_sample_git_repo), "bug_report": "sse end test"},
            )
            assert r.status_code == 202
            run_id = r.json()["run_id"]
            await worker.wait_idle()

            async with client.stream("GET", f"/api/runs/{run_id}/stream") as sse_res:
                assert sse_res.status_code == 200
                lines = [line async for line in sse_res.aiter_lines()]
            frames = _extract_sse_frames(lines)
            assert len(frames) >= 2
            assert frames[-1] == ("stream_end", "{}")
        await worker.shutdown()


async def test_benchmarks_include_repo_path_and_launch_from_benchmark_id(
    fake_llm_happy: FakeLLMClient,
    fake_sandbox_fix_passes: FakeSandboxRunner,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify GET /api/benchmarks emits repo_path and POST /api/runs materialises benchmark:."""
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    (cases_dir / "case_01.json").write_text(
        json.dumps(
            {
                "case_id": "case_01",
                "category": "boundary",
                "title": "Addition sign error",
                "bug_report": "add(1, 2) returns -1",
                "expected_reproducible": True,
                "files": {
                    "app.py": "def add(a, b):\n    return a - b\n",
                    "tests/test_app.py": (
                        "from app import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"
                    ),
                },
            }
        ),
        encoding="utf-8",
    )

    repo = InMemoryRunRepository()
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")
    async with aiosqlite.connect(str(tmp_path / "cp_bench.db")) as conn:
        cp = AsyncSqliteSaver(conn, serde=build_checkpoint_serializer())
        worker = SequentialRunWorker(
            repo=repo,
            checkpointer=cp,
            llm=fake_llm_happy,
            sandbox=fake_sandbox_fix_passes,
            runs_root=settings.runs_dir,
        )
        await worker.start()
        app = create_app(
            settings,
            repo,
            worker,
            fake_sandbox_fix_passes,
            fake_llm_happy,
            cases_dir=cases_dir,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            bench_res = await client.get("/api/benchmarks")
            assert bench_res.status_code == 200
            items = bench_res.json()
            assert len(items) == 1
            assert items[0]["repo_path"] == "benchmark:case_01"

            missing_res = await client.post(
                "/api/runs",
                json={"repo_path": "benchmark:does_not_exist", "bug_report": "missing"},
            )
            assert missing_res.status_code == 404

            create_res = await client.post(
                "/api/runs",
                json={"repo_path": "benchmark:case_01", "bug_report": "add(1, 2) returns -1"},
            )
            assert create_res.status_code == 202
            run_id = create_res.json()["run_id"]
            await worker.wait_idle()

            expected_repo = (settings.runs_dir / "_benchmarks" / "case_01").resolve()
            assert (expected_repo / ".git").is_dir()

            detail = (await client.get(f"/api/runs/{run_id}")).json()
            assert Path(detail["config"]["repo_path"]).resolve() == expected_repo
            assert detail["status"] == "AWAITING_APPROVAL"

            # Re-launching the same benchmark reuses the materialised repo cleanly.
            second_res = await client.post(
                "/api/runs",
                json={"repo_path": "benchmark:case_01", "bug_report": "add(1, 2) returns -1"},
            )
            assert second_res.status_code == 202
            await worker.wait_idle()
        await worker.shutdown()

    # Verify create_default_app() defaults cases_dir to repo-root benchmarks/cases.
    repo_root = Path(__file__).resolve().parents[2]
    monkeypatch.chdir(repo_root / "backend")
    default_app = create_default_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=default_app),
        base_url="http://test",
    ) as client:
        default_bench = await client.get("/api/benchmarks")
        assert default_bench.status_code == 200
        default_items = default_bench.json()
        assert len(default_items) == 20
        assert default_items[0]["repo_path"] == "benchmark:case_01"


async def test_submit_decision_reverts_status_when_ainvoke_raises_invalid_human_action(
    fake_llm_happy: FakeLLMClient,
    fake_sandbox_fix_passes: FakeSandboxRunner,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify submit_decision reverts RunRecord.status on InvalidHumanActionError."""
    repo = InMemoryRunRepository()
    now = utc_now_iso()
    record = RunRecord(
        run_id="run-invalid-resume",
        thread_id="thread-run-invalid-resume",
        status=RunStatus.PAUSED_INFRA_ERROR,
        config=RunConfig(repo_path=str(tmp_path), bug_report="infra pause"),
        model="qwen2.5:7b",
        created_at=now,
        updated_at=now,
        failed_node=None,
    )
    await repo.create_run(record)

    async with aiosqlite.connect(str(tmp_path / "cp_revert.db")) as conn:
        cp = AsyncSqliteSaver(conn, serde=build_checkpoint_serializer())
        worker = SequentialRunWorker(
            repo=repo,
            checkpointer=cp,
            llm=fake_llm_happy,
            sandbox=fake_sandbox_fix_passes,
            runs_root=tmp_path / "runs",
        )

        class _InvalidResumeGraph:
            async def ainvoke(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
                raise InvalidHumanActionError("Cannot retry from checkpoint: invalid failed_node.")

        monkeypatch.setattr(worker, "_build_run_graph", lambda _run_id: _InvalidResumeGraph())

        with pytest.raises(DecisionConflictError, match="invalid failed_node"):
            await worker.submit_decision(
                record.run_id,
                HumanAction(action=HumanActionType.RETRY_FROM_CHECKPOINT),
            )

        persisted = await repo.get_run(record.run_id)
        assert persisted is not None
        assert persisted.status == RunStatus.PAUSED_INFRA_ERROR
