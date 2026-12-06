"""FastAPI application, REST endpoints and SSE stream server for MultiGents."""

import asyncio
import json
import shutil
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from multigents.config import _REPO_ROOT, Settings, get_settings
from multigents.eval.corpus import BenchmarkCase, load_corpus, materialise_case_repo
from multigents.graph import InvalidHumanActionError
from multigents.llm import LLMClient, OllamaOpenAIClient
from multigents.sandbox import DockerSandboxRunner, SandboxRunner
from multigents.schemas import HumanAction, RunConfig, RunStatus, TraceEvent
from multigents.storage import (
    PostgresRunRepository,
    RunRecord,
    RunRepository,
    build_checkpoint_serializer,
)
from multigents.worker import (
    DecisionConflictError,
    RunNotFoundError,
    SequentialRunWorker,
)


class CreateRunResponse(BaseModel):
    """Response payload returned when a new run is accepted onto the worker queue."""

    run_id: str
    status: RunStatus


class RunDetailResponse(RunRecord):
    """Full run state combined with persisted ordered TraceEvent history."""

    events: list[TraceEvent] = Field(default_factory=list)


class ServiceHealth(BaseModel):
    """Connectivity status for an individual backend dependency."""

    ok: bool
    detail: str


class HealthResponse(BaseModel):
    """Aggregated health summary across PostgreSQL, Docker and Ollama."""

    postgres: ServiceHealth
    docker: ServiceHealth
    ollama: ServiceHealth


def _load_benchmark_metadata(cases_dir: Path | None) -> list[dict[str, Any]]:
    """Load non-bulky benchmark case metadata dicts from cases_dir if available."""
    if cases_dir is None or not cases_dir.is_dir():
        return []

    items: list[dict[str, Any]] = []
    for path in sorted(cases_dir.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        meta = {k: v for k, v in raw.items() if k not in ("files", "reference_patch")}
        case_id = str(raw.get("case_id") or path.stem)
        meta["repo_path"] = f"benchmark:{case_id}"
        if isinstance(raw.get("files"), dict):
            meta["file_names"] = sorted(raw["files"].keys())
        items.append(meta)
    return items


def _find_benchmark_case(cases_dir: Path | None, case_id: str) -> BenchmarkCase | None:
    """Resolve and validate a BenchmarkCase by case_id from cases_dir."""
    if (
        not case_id
        or "/" in case_id
        or "\\" in case_id
        or ".." in case_id
        or cases_dir is None
        or not cases_dir.is_dir()
    ):
        return None
    for case in load_corpus(cases_dir):
        if case.case_id == case_id:
            return case
    return None


def _ensure_benchmark_repo(case: BenchmarkCase, bench_dir: Path) -> Path:
    """Materialise case into bench_dir if not already a valid Git repository."""
    if (bench_dir / ".git").is_dir():
        probe = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=bench_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if probe.returncode == 0:
            return bench_dir
        shutil.rmtree(bench_dir, ignore_errors=True)
    elif bench_dir.exists():
        shutil.rmtree(bench_dir, ignore_errors=True)
    return materialise_case_repo(case, bench_dir)


async def _probe_async(check_fn: Callable[[], Awaitable[tuple[bool, str]]]) -> ServiceHealth:
    try:
        ok, detail = await check_fn()
        return ServiceHealth(ok=bool(ok), detail=str(detail))
    except Exception as exc:
        return ServiceHealth(ok=False, detail=str(exc))


async def _probe_sync(check_fn: Callable[[], tuple[bool, str]]) -> ServiceHealth:
    try:
        ok, detail = await asyncio.to_thread(check_fn)
        return ServiceHealth(ok=bool(ok), detail=str(detail))
    except Exception as exc:
        return ServiceHealth(ok=False, detail=str(exc))


def _resolve_default_cases_dir() -> Path | None:
    """Locate benchmarks/cases relative to repo root or working directory."""
    repo_cases = _REPO_ROOT / "benchmarks" / "cases"
    if repo_cases.is_dir():
        return repo_cases
    for candidate in (Path("benchmarks/cases"), Path("../benchmarks/cases")):
        if candidate.is_dir():
            return candidate
    return None


def create_app(
    settings: Settings,
    repo: RunRepository,
    worker: SequentialRunWorker,
    sandbox: SandboxRunner,
    llm: LLMClient,
    cases_dir: Path | None = None,
    *,
    lifespan: Any = None,
) -> FastAPI:
    """Construct the FastAPI application wired to repository, worker and health probes."""
    app = FastAPI(title="MultiGents API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.settings = settings
    app.state.repo = repo
    app.state.worker = worker
    benchmark_lock = asyncio.Lock()

    @app.post("/api/runs", status_code=202, response_model=CreateRunResponse)
    async def create_run(config: RunConfig) -> CreateRunResponse:
        resolved_config = config
        if config.repo_path.startswith("benchmark:"):
            case_id = config.repo_path.removeprefix("benchmark:").strip()
            matched_case = _find_benchmark_case(cases_dir, case_id)
            if matched_case is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Benchmark case {case_id!r} not found.",
                )
            bench_dir = settings.runs_dir / "_benchmarks" / case_id
            async with benchmark_lock:
                materialised = await asyncio.to_thread(
                    _ensure_benchmark_repo, matched_case, bench_dir
                )
            resolved_config = config.model_copy(update={"repo_path": str(materialised.resolve())})

        run_id = f"run-{uuid4().hex[:12]}"
        record = await worker.enqueue(run_id, resolved_config)
        return CreateRunResponse(run_id=record.run_id, status=record.status)

    @app.get("/api/runs", response_model=list[RunRecord])
    async def list_runs(limit: int = Query(default=50, ge=1, le=200)) -> list[RunRecord]:
        return await repo.list_runs(limit=limit)

    @app.get("/api/runs/{run_id}", response_model=RunDetailResponse)
    async def get_run_detail(run_id: str) -> RunDetailResponse:
        record = await repo.get_run(run_id)
        if record is None:
            raise HTTPException(status_code=404, detail=f"Run {run_id!r} not found.")
        events = await repo.list_events(run_id)
        return RunDetailResponse(**record.model_dump(), events=events)

    @app.get("/api/runs/{run_id}/stream")
    async def stream_run_events(run_id: str, request: Request) -> EventSourceResponse:
        record = await repo.get_run(run_id)
        if record is None:
            raise HTTPException(status_code=404, detail=f"Run {run_id!r} not found.")

        async def _event_generator() -> AsyncIterator[dict[str, str]]:
            disconnected = False
            try:
                async for event in worker.subscribe(run_id):
                    if await request.is_disconnected():
                        disconnected = True
                        break
                    yield {"data": event.model_dump_json()}
                if not disconnected and not await request.is_disconnected():
                    yield {"event": "stream_end", "data": "{}"}
            except RunNotFoundError:
                return

        return EventSourceResponse(_event_generator())

    @app.post("/api/runs/{run_id}/decision", response_model=RunRecord)
    async def submit_run_decision(run_id: str, action: HumanAction) -> RunRecord:
        try:
            return await worker.submit_decision(run_id, action)
        except RunNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (DecisionConflictError, InvalidHumanActionError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/health", response_model=HealthResponse)
    async def check_health() -> HealthResponse:
        pg_health, docker_health, ollama_health = await asyncio.gather(
            _probe_async(repo.check_health),
            _probe_sync(sandbox.check_health),
            _probe_async(llm.check_health),
        )
        return HealthResponse(
            postgres=pg_health,
            docker=docker_health,
            ollama=ollama_health,
        )

    @app.get("/api/benchmarks")
    async def list_benchmarks() -> list[dict[str, Any]]:
        return _load_benchmark_metadata(cases_dir)

    return app


def create_default_app() -> FastAPI:
    """Build production FastAPI app wired to Postgres, Ollama, Docker and lifespan worker."""
    settings = get_settings()
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        conninfo=settings.postgres_dsn,
        open=False,
        min_size=1,
        max_size=10,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    repo = PostgresRunRepository(dsn=settings.postgres_dsn, pool=pool)
    llm = OllamaOpenAIClient.from_settings(settings)
    sandbox = DockerSandboxRunner()
    worker = SequentialRunWorker(
        repo=repo,
        checkpointer=None,
        llm=llm,
        sandbox=sandbox,
        runs_root=settings.runs_dir,
        model_name=settings.llm_model,
    )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            await pool.open(wait=True, timeout=10.0)
            await repo.init_schema()
            checkpointer = AsyncPostgresSaver(conn=pool, serde=build_checkpoint_serializer())
            await checkpointer.setup()
            worker.set_checkpointer(checkpointer)
            await worker.start()
            yield
        finally:
            await worker.shutdown()
            if not pool.closed:
                await pool.close()

    return create_app(
        settings=settings,
        repo=repo,
        worker=worker,
        sandbox=sandbox,
        llm=llm,
        cases_dir=_resolve_default_cases_dir(),
        lifespan=_lifespan,
    )


def main() -> None:
    """Run the FastAPI server with a SelectorEventLoop on Windows for psycopg async."""
    loop_setting = "asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto"
    uvicorn.run(
        "multigents.api:create_default_app",
        factory=True,
        host="127.0.0.1",
        port=8000,
        loop=loop_setting,
    )


if __name__ == "__main__":
    main()
