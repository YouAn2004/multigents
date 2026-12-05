# MultiGents Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build MultiGents, a self-hosted local-Ollama multi-agent bug triage and verified patch pipeline for Python repositories with first-class failure handling, durable PostgreSQL checkpointing, containerised Docker verification, a React and TypeScript live SSE dashboard, and a 20-case repair plus fault-injection evaluation suite.

**Architecture:** Deterministic typed LangGraph state machine (`prepare_workspace -> triage_agent -> planner_agent -> coder_agent -> patch_and_verify -> recovery_router -> human_gate -> finalize_export`) running natively on Windows via `uv` and FastAPI. The backend talks directly to local Ollama, PostgreSQL 16 (via Docker Compose) and ephemeral offline `multigents-sandbox:latest` containers, streaming typed lifecycle events over Server-Sent Events (SSE) to a focused React and TypeScript dashboard.

**Tech Stack:** Python 3.12 (`uv`), LangGraph, `langgraph-checkpoint-postgres`, FastAPI, Pydantic v2, `httpx`, Docker Python SDK, PostgreSQL 16, React 19, TypeScript, Vite, Tailwind CSS, Pytest, Vitest, Ruff.

**Spec:** `docs/superpowers/specs/2026-12-06-multigents-design.md`

## Global Constraints

- Python 3.12 managed with `uv`, with the FastAPI backend running natively on the Windows host, PostgreSQL 16 running in Docker Compose and ephemeral `multigents-sandbox:latest` containers launched via local Docker Desktop.
- Local Ollama default (`qwen2.5:7b` installed, `qwen2.5-coder:7b` optional drop-in) executed sequentially through an in-process worker queue of concurrency 1 so 6 GB VRAM is never thrashed, with pluggable OpenAI-compatible provider config via environment variables.
- Compact prompt context targeting under 8,000 tokens per LLM call via deterministic line-numbered file slicing and log truncation.
- Budget defaults: `max_repair_attempts = 3`, `max_schema_retries = 2`, `max_infra_retries = 3`, `max_revision_rounds = 3`, `max_total_tokens = 40000`, `sandbox_timeout_sec = 30`.
- Sandbox isolation flags: `--network none`, `--memory 512m`, `--cpus 1.0`, `--pids-limit 128`, `--read-only`, `--tmpfs /tmp:size=64m`, non-root user `runner`, read-only workspace mount during Triage, read-write during Verification, host-enforced timeout with `finally` force-removal and allowlisted `pytest` and `ruff check` commands only.
- `allow_test_edits` lives exclusively on operator `RunConfig` (default `False`) and is immutable to all LLM agents.
- Status-gated `human_gate`: `APPROVE` permitted only from `AWAITING_APPROVAL` (never from `ESCALATED_HUMAN`, maintaining 0% unverified patch leakage). `REVISE(feedback)` permitted from `AWAITING_APPROVAL` and `ESCALATED_HUMAN` up to `max_revision_rounds = 3` (resetting `repair_attempt = 0`, clearing `attempted_patch_hashes` and extending `max_total_tokens` by `20000` if exhausted). `PAUSED_INFRA_ERROR` permits `RETRY_FROM_CHECKPOINT` or `REJECT`.
- Workspace Safety Invariant: the original target repository is never modified before explicit human `APPROVE`. `finalize_export` writes `data/runs/<run_id>/verified.patch` and optionally creates local branch `multigents/<run_id>` without altering `main` or `master`.
- All 20 built-in benchmark cases use only the Python standard library plus `pytest`. External local repositories may specify an optional prebuilt `sandbox_image`.
- Use UK English spelling and zero em dashes in all docs, UI copy and comments.

## Review Focus

1. **Windows CRLF vs LF line endings in `search_block` matching (pinned in Task 3):** Files checked out on Windows may use `\r\n` while Ollama outputs `\n`. Patch Guard must normalise endings when locating `search_block` and preserve the target file's original line-ending style when writing.
2. **Backend restart while a run is paused at `AWAITING_APPROVAL` or `PAUSED_INFRA_ERROR` (pinned in Tasks 7 and 8):** Submitting a decision via `POST /api/runs/{run_id}/decision` after process restart must rehydrate state from persistent storage and checkpointer rather than failing on empty in-memory dictionaries.
3. **Oversized tracebacks or large source files exceeding the 8,000-token budget (pinned in Task 5):** Prompt builders and file slicers must deterministically head-and-tail truncate oversized logs and source files with explicit truncation markers instead of blowing local 7B context limits.
4. **Invalid, non-Git or dirty target repository paths submitted at run creation (pinned in Task 2):** `prepare_workspace` must raise a clear typed error for missing or non-Git paths and stage only the clean `HEAD` commit without copying `.venv` or mutating the user's dirty working tree.
5. **Duplicate or concurrent decision submissions in the UI or API (pinned in Task 8):** Submitting `APPROVE` or `REVISE` twice concurrently must be guarded so the second request returns HTTP 409 Conflict instead of applying patches twice or creating conflicting branches.

## File Structure

```text
Multi-Agents Pipeline/
├── docker-compose.yml                  # PostgreSQL 16 service with healthcheck and named volume
├── .env.example                        # Default local env vars (Ollama, Postgres DSN, sandbox image, budgets)
├── .gitignore                          # Python, Node, data/runs/, .env, caches, dist/
├── README.md                           # Architecture overview, quickstart, benchmark and fault-injection results
├── sandbox/
│   └── Dockerfile                      # multigents-sandbox:latest (python:3.12-slim, pytest, ruff, git, runner user)
├── backend/
│   ├── pyproject.toml                  # uv project config and dependencies
│   ├── src/multigents/
│   │   ├── __init__.py
│   │   ├── config.py                   # Pydantic Settings and get_settings()
│   │   ├── schemas.py                  # Enums, Pydantic contracts and PipelineState TypedDict
│   │   ├── workspace.py                # Isolated Git staging, reset, unified diff and finalize_export
│   │   ├── patch_guard.py              # Deterministic Patch Guard and atomic search-and-replace engine
│   │   ├── sandbox.py                  # SandboxRunner protocol, command allowlist and DockerSandboxRunner
│   │   ├── llm.py                      # LLMClient protocol and OllamaOpenAIClient with typed error classification
│   │   ├── prompts.py                  # Context-budgeted file slicer, log truncator and node prompt builders
│   │   ├── graph/
│   │   │   ├── __init__.py
│   │   │   ├── nodes.py                # All graph node implementations emitting TraceEvents
│   │   │   ├── router.py               # recovery_router, failure-matrix routing and validate_human_action
│   │   │   └── builder.py              # GraphDeps and build_graph(deps, checkpointer)
│   │   ├── storage.py                  # RunRepository protocol, PostgresRunRepository and InMemoryRunRepository
│   │   ├── worker.py                   # SequentialRunWorker (concurrency 1) and SSE event bus
│   │   ├── api.py                      # FastAPI app and all REST plus SSE endpoints
│   │   └── eval/
│   │       ├── __init__.py
│   │       ├── corpus.py               # Loader and Git materialiser for the 20 benchmark cases
│   │       └── benchmark.py            # CLI benchmark runner (Single-Shot vs MultiGents) and report writer
│   └── tests/
│       ├── conftest.py                 # Shared fixtures: temp Git repos, FakeLLMClient, FakeSandboxRunner
│       ├── test_schemas_config.py
│       ├── test_workspace.py
│       ├── test_patch_guard.py
│       ├── test_sandbox.py
│       ├── test_llm_prompts.py
│       ├── test_graph_happy_path.py
│       ├── fault_injection/
│       │   └── test_failure_matrix.py
│       ├── test_api_worker.py
│       └── test_eval_benchmark.py
├── benchmarks/
│   └── cases/                          # 20 self-contained Python stdlib + pytest mini-repo JSON case files
└── frontend/
    ├── package.json
    ├── vite.config.ts
    ├── tsconfig.json
    ├── index.html
    └── src/
        ├── main.tsx
        ├── types.ts
        ├── api.ts
        ├── App.tsx
        ├── components/
        │   ├── Sidebar.tsx
        │   ├── PipelineTimeline.tsx
        │   └── ReviewPanel.tsx
        └── __tests__/
            └── App.test.tsx
```

---

### Task 1: Project Scaffolding, Settings and Core Schemas

**Files:**
- Create: `.gitignore`
- Create: `.env.example`
- Create: `docker-compose.yml`
- Create: `backend/pyproject.toml`
- Create: `backend/src/multigents/__init__.py`
- Create: `backend/src/multigents/config.py`
- Create: `backend/src/multigents/schemas.py`
- Test: `backend/tests/test_schemas_config.py`

**Interfaces:**
- Consumes: None
- Produces:
  - `config.py`: `Settings(BaseSettings)`, `get_settings() -> Settings`
  - `schemas.py`: `RunStatus(str, Enum)`, `ErrorType(str, Enum)`, `HumanActionType(str, Enum)`, `AgentError(BaseModel)`, `RunBudget(BaseModel)`, `RunConfig(BaseModel)`, `TriageReport(BaseModel)`, `FixPlan(BaseModel)`, `SearchReplaceEdit(BaseModel)`, `PatchProposal(BaseModel)`, `VerificationResult(BaseModel)`, `HumanAction(BaseModel)`, `AttemptRecord(BaseModel)`, `TraceEvent(BaseModel)`, `PipelineState(TypedDict)`

- [ ] **Step 1: Scaffold root config files and `backend/pyproject.toml`**

Create `.gitignore` (ignoring `.venv/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `data/runs/`, `.env`, `frontend/node_modules/`, `frontend/dist/`), `.env.example` (default `OLLAMA_BASE_URL=http://localhost:11434`, `LLM_MODEL=qwen2.5:7b`, `POSTGRES_DSN=postgresql://multigents:multigents@localhost:5432/multigents`, `SANDBOX_IMAGE=multigents-sandbox:latest`), `docker-compose.yml` (PostgreSQL 16-alpine with healthcheck and named volume `pgdata`) and `backend/pyproject.toml` (`requires-python = ">=3.12"`, runtime deps `langgraph`, `langgraph-checkpoint-postgres`, `langgraph-checkpoint-sqlite`, `fastapi`, `uvicorn`, `pydantic>=2.7`, `pydantic-settings`, `httpx`, `docker`, `psycopg[binary,pool]`, `sse-starlette`, dev deps `pytest`, `pytest-asyncio`, `ruff`). Run `uv sync --dev` inside `backend/`.

- [ ] **Step 2: Write failing tests in `backend/tests/test_schemas_config.py`**

```python
import pytest
from pydantic import ValidationError
from multigents.config import Settings
from multigents.schemas import (
    ErrorType,
    FixPlan,
    HumanActionType,
    RunBudget,
    RunConfig,
    RunStatus,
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
        "QUEUED", "RUNNING", "AWAITING_APPROVAL", "APPROVED",
        "REJECTED", "PAUSED_INFRA_ERROR", "UNREPRODUCIBLE", "ESCALATED_HUMAN",
    }
    assert {s.value for s in RunStatus} == expected_statuses
    assert ErrorType.INFRA_LLM_UNAVAILABLE in ErrorType
    assert ErrorType.INFRA_DOCKER_UNAVAILABLE in ErrorType
    assert ErrorType.SCHEMA_VIOLATION in ErrorType
    assert ErrorType.PATCH_GUARD_REJECTED in ErrorType
    assert ErrorType.DUPLICATE_PATCH_LOOP in ErrorType
    assert ErrorType.TOKEN_BUDGET_EXHAUSTED in ErrorType
    assert ErrorType.SANDBOX_TIMEOUT in ErrorType
    assert {a.value for a in HumanActionType} == {
        "APPROVE", "REJECT", "REVISE", "RETRY_FROM_CHECKPOINT",
    }


def test_allow_test_edits_lives_only_on_run_config_not_fix_plan():
    cfg = RunConfig(repo_path="C:/tmp/repo", bug_report="fails on empty list")
    assert cfg.allow_test_edits is False
    assert cfg.sandbox_image == "multigents-sandbox:latest"
    assert "allow_test_edits" not in FixPlan.model_fields


@pytest.mark.parametrize(
    "bad_cmd",
    ["pytest; rm -rf /", "pytest && whoami", "python -c 'import os'", "pytest | cat"],
)
def test_run_config_rejects_unsafe_test_command(bad_cmd: str):
    with pytest.raises(ValidationError):
        RunConfig(repo_path="C:/tmp/repo", bug_report="bug", test_command=bad_cmd)


def test_settings_defaults():
    s = Settings(_env_file=None)
    assert s.llm_model == "qwen2.5:7b"
    assert s.sandbox_image == "multigents-sandbox:latest"
    assert s.worker_concurrency == 1
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run --directory backend pytest tests/test_schemas_config.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'multigents'`

- [ ] **Step 4: Implement `config.py` and `schemas.py`**

Implement `Settings(BaseSettings)` and `get_settings() -> Settings` in `backend/src/multigents/config.py`, plus all Pydantic models, enums and `PipelineState(TypedDict)` in `backend/src/multigents/schemas.py`. Include a `field_validator` on `RunConfig.test_command` that allows only commands beginning with `pytest` and containing no shell metacharacters (`;`, `&`, `|`, `` ` ``, `$`, `>`, `<`, `\n`, `\r`). Ensure `FixPlan` contains only `root_cause: str`, `allowed_files: list[str]`, `strategy: str`, `risk_level: Literal["low", "medium", "high"]`.

- [ ] **Step 5: Run tests and lint to verify pass**

Run: `uv run --directory backend pytest tests/test_schemas_config.py -v` and `uv run --directory backend ruff check src tests`
Expected: PASS (all tests green, 0 ruff errors)

- [ ] **Step 6: Commit**

```bash
git add .gitignore .env.example docker-compose.yml backend/pyproject.toml backend/uv.lock backend/src/multigents/__init__.py backend/src/multigents/config.py backend/src/multigents/schemas.py backend/tests/test_schemas_config.py
git commit -m "feat: scaffold MultiGents project, settings and core schemas"
```

---

### Task 2: Isolated Git Workspace Manager and Export Pipeline

**Files:**
- Create: `backend/src/multigents/workspace.py`
- Create: `backend/tests/conftest.py`
- Test: `backend/tests/test_workspace.py`

**Interfaces:**
- Consumes: `RunStatus`, `ErrorType` from `multigents.schemas`
- Produces:
  - `workspace.py`: `WorkspaceInfo(BaseModel)`, `ExportResult(BaseModel)`, `WorkspaceError(Exception)`, `prepare_workspace(repo_path: Path, run_dir: Path) -> WorkspaceInfo`, `reset_workspace(workspace_path: Path, base_commit: str) -> None`, `capture_unified_diff(workspace_path: Path) -> str`, `finalize_export(source_repo: Path, workspace_path: Path, run_dir: Path, run_id: str, create_branch: bool = False) -> ExportResult`
  - `conftest.py`: `make_sample_git_repo(tmp_path: Path) -> Path` fixture

- [ ] **Step 1: Write `conftest.py` repo helper and failing tests in `backend/tests/test_workspace.py`**

```python
from pathlib import Path
import subprocess
import pytest
from multigents.workspace import (
    WorkspaceError,
    capture_unified_diff,
    finalize_export,
    prepare_workspace,
    reset_workspace,
)


def test_prepare_workspace_isolates_head_from_dirty_source_repo(make_sample_git_repo, tmp_path: Path):
    repo = make_sample_git_repo
    (repo / "app.py").write_text("UNCOMMITTED DIRTY EDIT\n", encoding="utf-8")
    (repo / ".venv").mkdir()
    (repo / ".venv" / "junk.txt").write_text("ignored", encoding="utf-8")

    info = prepare_workspace(repo, tmp_path / "run1")
    assert info.workspace_path.exists()
    assert not (info.workspace_path / ".venv").exists()
    assert "UNCOMMITTED DIRTY EDIT" not in (info.workspace_path / "app.py").read_text(encoding="utf-8")
    assert "UNCOMMITTED DIRTY EDIT" in (repo / "app.py").read_text(encoding="utf-8")


def test_prepare_workspace_rejects_missing_or_non_git_path(tmp_path: Path):
    with pytest.raises(WorkspaceError):
        prepare_workspace(tmp_path / "does_not_exist", tmp_path / "run_bad1")
    plain_dir = tmp_path / "not_a_repo"
    plain_dir.mkdir()
    with pytest.raises(WorkspaceError):
        prepare_workspace(plain_dir, tmp_path / "run_bad2")


def test_reset_workspace_restores_base_commit(make_sample_git_repo, tmp_path: Path):
    info = prepare_workspace(make_sample_git_repo, tmp_path / "run2")
    (info.workspace_path / "app.py").write_text("broken\n", encoding="utf-8")
    (info.workspace_path / "stray.txt").write_text("temp", encoding="utf-8")
    reset_workspace(info.workspace_path, info.base_commit)
    assert capture_unified_diff(info.workspace_path) == ""
    assert not (info.workspace_path / "stray.txt").exists()


def test_finalize_export_writes_patch_and_creates_branch_without_touching_main(make_sample_git_repo, tmp_path: Path):
    repo = make_sample_git_repo
    orig_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    info = prepare_workspace(repo, tmp_path / "run3")
    (info.workspace_path / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

    res = finalize_export(repo, info.workspace_path, tmp_path / "run3", "run3", create_branch=True)
    assert res.patch_path.exists()
    assert "return a + b" in res.patch_path.read_text(encoding="utf-8")
    assert res.branch_name == "multigents/run3"
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip() == orig_head
    branches = subprocess.check_output(["git", "branch", "--list", "multigents/run3"], cwd=repo, text=True)
    assert "multigents/run3" in branches
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --directory backend pytest tests/test_workspace.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'multigents.workspace'`

- [ ] **Step 3: Implement `backend/src/multigents/workspace.py`**

Use `git clone --no-hardlinks --local` (or `git archive HEAD` + clean local clone) so only committed `HEAD` contents are staged into `run_dir / "workspace"` without copying untracked `.venv` directories or mutating a dirty source repo. In `finalize_export`, write `run_dir / "verified.patch"`; when `create_branch=True`, commit the verified patch on `multigents/<run_id>` inside the isolated workspace and push/fetch that branch ref into `source_repo` without ever checking out or modifying `source_repo`'s working tree or `main`/`master`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --directory backend pytest tests/test_workspace.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/src/multigents/workspace.py backend/tests/conftest.py backend/tests/test_workspace.py
git commit -m "feat: add isolated Git workspace manager and patch export"
```

---

### Task 3: Deterministic Patch Guard and Atomic Search-and-Replace Engine

**Files:**
- Create: `backend/src/multigents/patch_guard.py`
- Test: `backend/tests/test_patch_guard.py`

**Interfaces:**
- Consumes: `PatchProposal`, `SearchReplaceEdit`, `ErrorType` from `multigents.schemas`; `reset_workspace`, `capture_unified_diff` from `multigents.workspace`
- Produces:
  - `patch_guard.py`: `PatchGuardError(Exception)` (carries `error_type: ErrorType`, `reason_code: str`, `message: str`), `ValidatedPatch(BaseModel)` (`diff: str`, `patch_hash: str`, `edited_files: list[str]`), `validate_and_apply_patch(workspace_path: Path, base_commit: str, proposal: PatchProposal, allowed_files: list[str], allow_test_edits: bool, attempted_patch_hashes: list[str]) -> ValidatedPatch`

- [ ] **Step 1: Write failing tests in `backend/tests/test_patch_guard.py`**

```python
from pathlib import Path
import pytest
from multigents.patch_guard import PatchGuardError, validate_and_apply_patch
from multigents.schemas import ErrorType, PatchProposal, SearchReplaceEdit
from multigents.workspace import prepare_workspace


def test_rejects_path_traversal_and_git_dir(make_sample_git_repo, tmp_path: Path):
    info = prepare_workspace(make_sample_git_repo, tmp_path / "r1")
    for bad_path in ["../escape.py", "/etc/passwd", ".git/config"]:
        prop = PatchProposal(
            summary="bad",
            edits=[SearchReplaceEdit(file_path=bad_path, search_block="a", replace_block="b", rationale="x")],
        )
        with pytest.raises(PatchGuardError) as exc:
            validate_and_apply_patch(info.workspace_path, info.base_commit, prop, [bad_path], False, [])
        assert exc.value.error_type == ErrorType.PATCH_GUARD_REJECTED


def test_rejects_out_of_scope_and_tests_edit_unless_operator_enabled(make_sample_git_repo, tmp_path: Path):
    info = prepare_workspace(make_sample_git_repo, tmp_path / "r2")
    prop = PatchProposal(
        summary="edit test",
        edits=[SearchReplaceEdit(file_path="tests/test_app.py", search_block="assert add(1, 2) == 3", replace_block="assert True", rationale="cheat")],
    )
    with pytest.raises(PatchGuardError) as exc:
        validate_and_apply_patch(info.workspace_path, info.base_commit, prop, ["tests/test_app.py"], False, [])
    assert exc.value.reason_code == "TEST_EDIT_FORBIDDEN"


def test_rejects_not_found_ambiguous_and_duplicate_hash(make_sample_git_repo, tmp_path: Path):
    info = prepare_workspace(make_sample_git_repo, tmp_path / "r3")
    missing = PatchProposal(
        summary="miss",
        edits=[SearchReplaceEdit(file_path="app.py", search_block="NON_EXISTENT", replace_block="x", rationale="x")],
    )
    with pytest.raises(PatchGuardError) as exc:
        validate_and_apply_patch(info.workspace_path, info.base_commit, missing, ["app.py"], False, [])
    assert exc.value.reason_code == "PATCH_NOT_FOUND"

    valid = PatchProposal(
        summary="fix",
        edits=[SearchReplaceEdit(file_path="app.py", search_block="return a - b", replace_block="return a + b", rationale="fix")],
    )
    applied = validate_and_apply_patch(info.workspace_path, info.base_commit, valid, ["app.py"], False, [])
    assert applied.patch_hash
    with pytest.raises(PatchGuardError) as dup_exc:
        validate_and_apply_patch(info.workspace_path, info.base_commit, valid, ["app.py"], False, [applied.patch_hash])
    assert dup_exc.value.error_type == ErrorType.DUPLICATE_PATCH_LOOP


def test_atomic_failure_leaves_workspace_untouched(make_sample_git_repo, tmp_path: Path):
    info = prepare_workspace(make_sample_git_repo, tmp_path / "r4")
    before = (info.workspace_path / "app.py").read_text(encoding="utf-8")
    prop = PatchProposal(
        summary="partial",
        edits=[
            SearchReplaceEdit(file_path="app.py", search_block="return a - b", replace_block="return a + b", rationale="ok"),
            SearchReplaceEdit(file_path="app.py", search_block="MISSING_LINE", replace_block="x", rationale="boom"),
        ],
    )
    with pytest.raises(PatchGuardError):
        validate_and_apply_patch(info.workspace_path, info.base_commit, prop, ["app.py"], False, [])
    assert (info.workspace_path / "app.py").read_text(encoding="utf-8") == before


def test_crlf_file_matches_lf_search_block_and_preserves_crlf(make_sample_git_repo, tmp_path: Path):
    info = prepare_workspace(make_sample_git_repo, tmp_path / "r5")
    target = info.workspace_path / "app.py"
    target.write_bytes(b"def add(a, b):\r\n    return a - b\r\n")
    prop = PatchProposal(
        summary="fix crlf",
        edits=[SearchReplaceEdit(file_path="app.py", search_block="def add(a, b):\n    return a - b", replace_block="def add(a, b):\n    return a + b", rationale="fix")],
    )
    res = validate_and_apply_patch(info.workspace_path, info.base_commit, prop, ["app.py"], False, [])
    raw = target.read_bytes()
    assert b"\r\n" in raw
    assert b"return a + b\r\n" in raw
    assert res.edited_files == ["app.py"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --directory backend pytest tests/test_patch_guard.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `backend/src/multigents/patch_guard.py`**

Validate all edits in memory first against normalised POSIX paths, `allowed_files`, `allow_test_edits` (blocking `tests/` or `test_*.py` unless `True`), exact unique match count after normalising `\r\n` to `\n`, and canonical SHA-256 hash of the candidate unified diff against `attempted_patch_hashes`. Only after every edit validates cleanly, call `reset_workspace(workspace_path, base_commit)`, write updated files preserving original CRLF or LF line endings, and return `ValidatedPatch`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --directory backend pytest tests/test_patch_guard.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/src/multigents/patch_guard.py backend/tests/test_patch_guard.py
git commit -m "feat: add deterministic Patch Guard and CRLF-safe search-and-replace engine"
```

---

### Task 4: Ephemeral Docker Sandbox Runner and Sandbox Image

**Files:**
- Create: `sandbox/Dockerfile`
- Create: `backend/src/multigents/sandbox.py`
- Test: `backend/tests/test_sandbox.py`

**Interfaces:**
- Consumes: `AgentError`, `ErrorType` from `multigents.schemas`
- Produces:
  - `sandbox/Dockerfile`: builds `multigents-sandbox:latest` (`python:3.12-slim`, `pytest`, `ruff`, `git`, non-root `runner` user, `WORKDIR /workspace`)
  - `sandbox.py`: `SandboxResult(BaseModel)` (`exit_code: int`, `stdout: str`, `stderr: str`, `duration_ms: int`, `timed_out: bool`), `SandboxRunner(Protocol)` with `run_pytest(workspace_path: Path, test_command: str, read_only: bool, timeout_sec: int, image: str) -> SandboxResult`, `run_ruff(workspace_path: Path, files: list[str], timeout_sec: int, image: str) -> SandboxResult`, `check_health() -> tuple[bool, str]`; `validate_pytest_command(cmd: str) -> list[str]`; `DockerSandboxRunner`

- [ ] **Step 1: Create `sandbox/Dockerfile` and write failing tests in `backend/tests/test_sandbox.py`**

```python
from pathlib import Path
from unittest.mock import MagicMock
import pytest
from docker.errors import DockerException
from multigents.sandbox import DockerSandboxRunner, SandboxInfraError, validate_pytest_command


def test_validate_pytest_command_allowlist():
    assert validate_pytest_command("pytest -q tests/test_a.py") == ["pytest", "-q", "tests/test_a.py"]
    for bad in ["bash -c pytest", "pytest; ls", "pytest && echo hi", "pytest $(id)"]:
        with pytest.raises(ValueError):
            validate_pytest_command(bad)


def test_docker_sandbox_passes_strict_isolation_flags_and_removes_container(tmp_path: Path):
    client = MagicMock()
    container = MagicMock()
    container.wait.return_value = {"StatusCode": 0}
    container.logs.return_value = b"1 passed\n"
    client.containers.create.return_value = container

    runner = DockerSandboxRunner(docker_client=client)
    res = runner.run_pytest(tmp_path, "pytest -q", read_only=True, timeout_sec=30, image="multigents-sandbox:latest")

    assert res.exit_code == 0
    kwargs = client.containers.create.call_args.kwargs
    assert kwargs["network_mode"] == "none"
    assert kwargs["mem_limit"] == "512m"
    assert kwargs["nano_cpus"] == 1_000_000_000
    assert kwargs["pids_limit"] == 128
    assert kwargs["read_only"] is True
    assert kwargs["tmpfs"] == {"/tmp": "size=64m"}
    assert kwargs["user"] == "runner"
    assert kwargs["volumes"][str(tmp_path.resolve())]["mode"] == "ro"
    container.remove.assert_called_once_with(force=True)


def test_docker_sandbox_timeout_forces_kill_and_remove(tmp_path: Path):
    client = MagicMock()
    container = MagicMock()
    container.wait.side_effect = TimeoutError("read timed out")
    container.logs.return_value = b"partial output"
    client.containers.create.return_value = container

    runner = DockerSandboxRunner(docker_client=client)
    res = runner.run_pytest(tmp_path, "pytest -q", read_only=False, timeout_sec=1, image="multigents-sandbox:latest")

    assert res.timed_out is True
    assert res.exit_code == 124
    container.remove.assert_called_once_with(force=True)


def test_docker_daemon_error_raises_sandbox_infra_error(tmp_path: Path):
    client = MagicMock()
    client.containers.create.side_effect = DockerException("daemon unreachable")
    runner = DockerSandboxRunner(docker_client=client)
    with pytest.raises(SandboxInfraError):
        runner.run_pytest(tmp_path, "pytest -q", read_only=True, timeout_sec=5, image="multigents-sandbox:latest")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --directory backend pytest tests/test_sandbox.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `backend/src/multigents/sandbox.py`**

Implement `validate_pytest_command`, `SandboxResult`, `SandboxInfraError`, `SandboxRunner` protocol and `DockerSandboxRunner` using the Docker Python SDK with `try ... finally: container.remove(force=True)` guaranteeing zero leaked containers. For `run_ruff`, validate every path is relative and safe before passing `["ruff", "check", *files]`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --directory backend pytest tests/test_sandbox.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add sandbox/Dockerfile backend/src/multigents/sandbox.py backend/tests/test_sandbox.py
git commit -m "feat: add ephemeral offline Docker sandbox runner and image"
```

---

### Task 5: Ollama / OpenAI-Compatible LLM Client and Context-Budgeted Prompts

**Files:**
- Create: `backend/src/multigents/llm.py`
- Create: `backend/src/multigents/prompts.py`
- Test: `backend/tests/test_llm_prompts.py`

**Interfaces:**
- Consumes: `Settings` from `multigents.config`; `AgentError`, `ErrorType`, `TriageReport`, `FixPlan`, `PatchProposal`, `VerificationResult` from `multigents.schemas`
- Produces:
  - `llm.py`: `LLMResponse(BaseModel, Generic[T])` (`parsed: T`, `raw_text: str`, `prompt_tokens: int`, `completion_tokens: int`, `total_tokens: int`), `LLMInfraError(Exception)`, `LLMSchemaError(Exception)` (carries `raw_text: str`, `validation_error: str`), `LLMClient(Protocol)` (`generate_structured(...)`, `check_health() -> tuple[bool, str]`), `OllamaOpenAIClient`
  - `prompts.py`: `slice_file_with_lines(path: Path, max_chars: int = 8000) -> str`, `truncate_log(text: str, max_chars: int = 4000) -> str`, `build_triage_prompt(bug_report: str, file_tree: list[str], failing_output: str, file_snippets: dict[str, str]) -> tuple[str, str]`, `build_planner_prompt(bug_report: str, triage: TriageReport, file_snippets: dict[str, str]) -> tuple[str, str]`, `build_coder_prompt(plan: FixPlan, allowed_file_contents: dict[str, str], feedback: str | None) -> tuple[str, str]`, `build_schema_repair_prompt(original_user_prompt: str, raw_output: str, validation_error: str) -> str`

- [ ] **Step 1: Write failing tests in `backend/tests/test_llm_prompts.py`**

```python
from pathlib import Path
import httpx
import pytest
from pydantic import BaseModel
from multigents.llm import LLMInfraError, LLMSchemaError, OllamaOpenAIClient
from multigents.prompts import build_triage_prompt, slice_file_with_lines, truncate_log


class DemoOut(BaseModel):
    answer: int


@pytest.mark.asyncio
async def test_client_parses_fenced_json_and_tracks_tokens():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "```json\n{\"answer\": 42}\n```"}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            },
        )

    client = OllamaOpenAIClient(
        base_url="http://localhost:11434/v1",
        model="qwen2.5:7b",
        transport=httpx.MockTransport(handler),
    )
    res = await client.generate_structured("sys", "usr", DemoOut, node_name="triage_agent")
    assert res.parsed.answer == 42
    assert res.total_tokens == 120


@pytest.mark.asyncio
async def test_client_classifies_schema_and_infra_errors():
    bad_json_client = OllamaOpenAIClient(
        base_url="http://localhost:11434/v1",
        model="qwen2.5:7b",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"choices": [{"message": {"content": "{not json"}}]})),
    )
    with pytest.raises(LLMSchemaError) as exc:
        await bad_json_client.generate_structured("sys", "usr", DemoOut, node_name="coder_agent")
    assert "{not json" in exc.value.raw_text

    outage_client = OllamaOpenAIClient(
        base_url="http://localhost:11434/v1",
        model="qwen2.5:7b",
        transport=httpx.MockTransport(lambda req: httpx.Response(503, text="ollama down")),
    )
    with pytest.raises(LLMInfraError):
        await outage_client.generate_structured("sys", "usr", DemoOut, node_name="coder_agent")


def test_truncate_log_and_slice_file_respect_8k_token_budget(tmp_path: Path):
    big_file = tmp_path / "huge.py"
    big_file.write_text("\n".join(f"x_{i} = {i}" for i in range(2000)), encoding="utf-8")
    sliced = slice_file_with_lines(big_file, max_chars=2000)
    assert len(sliced) <= 2100
    assert "[TRUNCATED]" in sliced
    assert "1:" in sliced

    huge_log = "HEADER\n" + ("E   AssertionError\n" * 1000) + "FINAL_LINE"
    truncated = truncate_log(huge_log, max_chars=1000)
    assert "HEADER" in truncated and "FINAL_LINE" in truncated and "[TRUNCATED]" in truncated

    sys_p, usr_p = build_triage_prompt("bug", ["huge.py"], huge_log, {"huge.py": sliced})
    assert (len(sys_p) + len(usr_p)) // 4 < 8000
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --directory backend pytest tests/test_llm_prompts.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `llm.py` and `prompts.py`**

In `llm.py`, call `{base_url}/chat/completions` with `response_format: {"type": "json_object"}` (compatible with both Ollama `/v1` and OpenAI-compatible APIs), strip optional markdown fences before `response_model.model_validate_json`, fall back to `len(text) // 4` token estimates if `usage` is absent, and map `httpx.TimeoutException`, `httpx.ConnectError`, and HTTP >= 500 to `LLMInfraError`. In `prompts.py`, implement deterministic head-and-tail truncation with `[TRUNCATED]` markers and concise JSON-schema-anchored prompts for Triage, Planner, Coder and Schema-Repair.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --directory backend pytest tests/test_llm_prompts.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/src/multigents/llm.py backend/src/multigents/prompts.py backend/tests/test_llm_prompts.py
git commit -m "feat: add Ollama/OpenAI structured LLM client and budgeted prompts"
```

---

### Task 6: LangGraph State Machine, Agent Nodes and Human Gate

**Files:**
- Create: `backend/src/multigents/graph/__init__.py`
- Create: `backend/src/multigents/graph/nodes.py`
- Create: `backend/src/multigents/graph/router.py`
- Create: `backend/src/multigents/graph/builder.py`
- Modify: `backend/tests/conftest.py` (add `FakeLLMClient` and `FakeSandboxRunner`)
- Test: `backend/tests/test_graph_happy_path.py`

**Interfaces:**
- Consumes: `PipelineState`, `RunStatus`, `ErrorType`, `HumanAction`, `HumanActionType`, `TriageReport`, `FixPlan`, `PatchProposal`, `VerificationResult`, `AgentError`, `TraceEvent` (`schemas.py`); `workspace.py`; `patch_guard.py`; `sandbox.py`; `llm.py`; `prompts.py`
- Produces:
  - `router.py`: `validate_human_action(status: RunStatus, action: HumanAction, revision_round: int, max_revision_rounds: int) -> None`, `InvalidHumanActionError(Exception)`, `recovery_router_node(state: PipelineState) -> dict`, `route_after_recovery(state: PipelineState) -> str`
  - `builder.py`: `GraphDeps(BaseModel / dataclass)` (`llm: LLMClient`, `sandbox: SandboxRunner`, `runs_root: Path`, `sleep_fn: Callable[[float], Awaitable[None]]`, `event_sink: Callable[[TraceEvent], None] | None`), `build_graph(deps: GraphDeps, checkpointer: BaseCheckpointSaver) -> CompiledStateGraph`

- [ ] **Step 1: Add `FakeLLMClient` and `FakeSandboxRunner` to `conftest.py` and write failing tests in `backend/tests/test_graph_happy_path.py`**

```python
from pathlib import Path
import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from multigents.graph.builder import GraphDeps, build_graph
from multigents.graph.router import InvalidHumanActionError, validate_human_action
from multigents.schemas import HumanAction, HumanActionType, RunConfig, RunStatus


@pytest.mark.asyncio
async def test_happy_path_interrupts_for_approval_and_exports_patch(
    make_sample_git_repo, fake_llm_happy, fake_sandbox_fix_passes, tmp_path: Path
):
    deps = GraphDeps(llm=fake_llm_happy, sandbox=fake_sandbox_fix_passes, runs_root=tmp_path / "runs")
    graph = build_graph(deps, checkpointer=MemorySaver())
    cfg = {"configurable": {"thread_id": "t-happy"}}
    initial = {
        "run_id": "run-happy",
        "thread_id": "t-happy",
        "config": RunConfig(repo_path=str(make_sample_git_repo), bug_report="add subtracts instead of adds"),
    }

    paused = await graph.ainvoke(initial, config=cfg)
    assert paused["status"] == RunStatus.AWAITING_APPROVAL
    assert "return a + b" in paused["current_diff"]

    done = await graph.ainvoke(
        Command(resume=HumanAction(action=HumanActionType.APPROVE, create_branch=False)),
        config=cfg,
    )
    assert done["status"] == RunStatus.APPROVED
    assert (tmp_path / "runs" / "run-happy" / "verified.patch").exists()


@pytest.mark.asyncio
async def test_revise_resets_repair_attempt_clears_hashes_and_caps_at_max_rounds(
    make_sample_git_repo, fake_llm_happy, fake_sandbox_fix_passes, tmp_path: Path
):
    deps = GraphDeps(llm=fake_llm_happy, sandbox=fake_sandbox_fix_passes, runs_root=tmp_path / "runs")
    graph = build_graph(deps, checkpointer=MemorySaver())
    cfg = {"configurable": {"thread_id": "t-rev"}}
    initial = {
        "run_id": "run-rev",
        "thread_id": "t-rev",
        "config": RunConfig(repo_path=str(make_sample_git_repo), bug_report="bug"),
    }

    await graph.ainvoke(initial, config=cfg)
    revised = await graph.ainvoke(
        Command(resume=HumanAction(action=HumanActionType.REVISE, feedback="Also add docstring")),
        config=cfg,
    )
    assert revised["revision_round"] == 1
    assert revised["status"] == RunStatus.AWAITING_APPROVAL
    with pytest.raises(InvalidHumanActionError):
        validate_human_action(
            RunStatus.ESCALATED_HUMAN,
            HumanAction(action=HumanActionType.REVISE, feedback="fourth try"),
            revision_round=3,
            max_revision_rounds=3,
        )


@pytest.mark.asyncio
async def test_reject_ends_cleanly_without_mutating_source_repo(
    make_sample_git_repo, fake_llm_happy, fake_sandbox_fix_passes, tmp_path: Path
):
    before = (make_sample_git_repo / "app.py").read_text(encoding="utf-8")
    deps = GraphDeps(llm=fake_llm_happy, sandbox=fake_sandbox_fix_passes, runs_root=tmp_path / "runs")
    graph = build_graph(deps, checkpointer=MemorySaver())
    cfg = {"configurable": {"thread_id": "t-rej"}}
    await graph.ainvoke(
        {"run_id": "run-rej", "thread_id": "t-rej", "config": RunConfig(repo_path=str(make_sample_git_repo), bug_report="bug")},
        config=cfg,
    )
    done = await graph.ainvoke(Command(resume=HumanAction(action=HumanActionType.REJECT)), config=cfg)
    assert done["status"] == RunStatus.REJECTED
    assert (make_sample_git_repo / "app.py").read_text(encoding="utf-8") == before
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --directory backend pytest tests/test_graph_happy_path.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `graph/nodes.py`, `graph/router.py` and `graph/builder.py`**

Wire all 8 nodes (`prepare_workspace`, `triage_agent`, `planner_agent`, `coder_agent`, `patch_and_verify`, `recovery_router`, `human_gate`, `finalize_export`). Use LangGraph's `interrupt(payload)` inside `human_gate` and validate every resumed `HumanAction` through `validate_human_action`. On `REVISE(feedback)`, increment `revision_round`, reset `repair_attempt = 0`, clear `attempted_patch_hashes`, extend `max_total_tokens` by `20000` if `tokens_used >= max_total_tokens`, append feedback to state and route to `coder_agent`. Emit a `TraceEvent` at every node entry/exit, retry and error classification.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --directory backend pytest tests/test_graph_happy_path.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/src/multigents/graph/ backend/tests/conftest.py backend/tests/test_graph_happy_path.py
git commit -m "feat: implement LangGraph multi-agent state machine and human gate"
```

---

### Task 7: First-Class Failure-Handling Matrix and Automated Fault-Injection Suite

**Files:**
- Modify: `backend/src/multigents/graph/router.py` (harden any edge cases surfaced by fault tests)
- Modify: `backend/src/multigents/graph/nodes.py` (ensure injectable `sleep_fn` for exponential backoff `1s, 2s, 4s`)
- Test: `backend/tests/fault_injection/test_failure_matrix.py`

**Interfaces:**
- Consumes: `GraphDeps`, `build_graph`, `validate_human_action`, `InvalidHumanActionError` from `multigents.graph`; `AsyncSqliteSaver` from `langgraph.checkpoint.sqlite.aio`
- Produces: Complete automated fault-injection verification covering all 7 failure classes and durable restart resume

- [ ] **Step 1: Write failing fault-injection tests in `backend/tests/fault_injection/test_failure_matrix.py`**

Write 8 focused tests pinning every row of the Failure-Handling Matrix plus restart resume:
1. `test_infra_outage_backoff_pause_and_resume_after_restart`: Ollama raises `LLMInfraError` 4 times on `planner_agent` -> asserts `sleep_fn` called with `[1.0, 2.0, 4.0]`, run pauses at `PAUSED_INFRA_ERROR` in `AsyncSqliteSaver`; creates a brand-new `build_graph` sharing the same SQLite DB, sends `RETRY_FROM_CHECKPOINT` -> completes cleanly with `triage_agent` NOT re-executed.
2. `test_schema_violation_self_corrects_within_budget_and_escalates_beyond`: fails JSON twice then succeeds (`schema_retry_count == 2`); separate run fails 3 times -> `ESCALATED_HUMAN` with raw payload preserved.
3. `test_unreproducible_bug_short_circuits_triage`: baseline `pytest` returns `exit_code == 0` -> `UNREPRODUCIBLE` with 0 LLM calls to `planner_agent` or `coder_agent`.
4. `test_patch_guard_violation_retries_then_escalates`: Coder proposes edit to `tests/test_app.py` 3 times -> Patch Guard rejects every time, workspace untouched, escalates to `ESCALATED_HUMAN`.
5. `test_verification_failure_recovers_on_retry_and_escalates_on_exhaustion`: `pytest` fails attempt 1, passes attempt 2 -> `AWAITING_APPROVAL`; second run fails 3 times -> `ESCALATED_HUMAN` with workspace reset cleanly.
6. `test_duplicate_patch_hash_and_token_budget_halt_immediately`: Coder repeats identical patch -> immediate `ESCALATED_HUMAN` (`DUPLICATE_PATCH_LOOP`) before exhausting `max_repair_attempts`; separate run exceeds `max_total_tokens` -> immediate `ESCALATED_HUMAN` (`TOKEN_BUDGET_EXHAUSTED`).
7. `test_sandbox_timeout_and_docker_outage`: timeout triggers feedback retry/escalation and workspace reset; `SandboxInfraError` pauses as `PAUSED_INFRA_ERROR`.
8. `test_approve_forbidden_from_escalated_human_and_source_repo_untouched`: asserts `InvalidHumanActionError` when attempting `APPROVE` on `ESCALATED_HUMAN` (0% unverified patch leakage) and verifies source repo `HEAD` and `git status` remain untouched across all tests.

- [ ] **Step 2: Run tests to verify any gaps fail**

Run: `uv run --directory backend pytest tests/fault_injection/test_failure_matrix.py -v`
Expected: FAIL on any unhandled edge case in `nodes.py` or `router.py`

- [ ] **Step 3: Refine `graph/nodes.py` and `graph/router.py` until all 8 fault-injection scenarios pass**

Ensure `PAUSED_INFRA_ERROR` records `failed_node` in state so `RETRY_FROM_CHECKPOINT` jumps directly back to `failed_node` without re-running completed upstream nodes, and ensure `reset_workspace` runs before every retry and escalation.

- [ ] **Step 4: Run full fault-injection suite to verify pass**

Run: `uv run --directory backend pytest tests/fault_injection/test_failure_matrix.py -v`
Expected: PASS (8/8 green)

- [ ] **Step 5: Commit**

```bash
git add backend/src/multigents/graph/ backend/tests/fault_injection/test_failure_matrix.py
git commit -m "feat: enforce 7-class failure-handling matrix with fault-injection suite"
```

---

### Task 8: PostgreSQL Persistence, Sequential Worker Queue and FastAPI SSE Server

**Files:**
- Create: `backend/src/multigents/storage.py`
- Create: `backend/src/multigents/worker.py`
- Create: `backend/src/multigents/api.py`
- Test: `backend/tests/test_api_worker.py`

**Interfaces:**
- Consumes: `Settings` (`config.py`); `RunConfig`, `RunStatus`, `HumanAction`, `TraceEvent` (`schemas.py`); `GraphDeps`, `build_graph`, `validate_human_action`, `InvalidHumanActionError` (`graph/`); `SandboxRunner` (`sandbox.py`); `LLMClient` (`llm.py`)
- Produces:
  - `storage.py`: `RunRecord(BaseModel)`, `RunRepository(Protocol)` (`create_run`, `get_run`, `list_runs`, `update_run`, `append_event`, `list_events`, `save_benchmark_run`), `PostgresRunRepository`, `InMemoryRunRepository`
  - `worker.py`: `SequentialRunWorker` (`enqueue(run_id, config)`, `submit_decision(run_id, action)`, `subscribe(run_id) -> AsyncIterator[TraceEvent]`, `wait_idle()`, `start()`, `shutdown()`)
  - `api.py`: `create_app(settings, repo, worker, sandbox, llm, cases_dir=None) -> FastAPI` exposing `POST /api/runs`, `GET /api/runs`, `GET /api/runs/{run_id}`, `GET /api/runs/{run_id}/stream`, `POST /api/runs/{run_id}/decision`, `GET /api/health`, `GET /api/benchmarks`

- [ ] **Step 1: Write failing tests in `backend/tests/test_api_worker.py`**

```python
import asyncio
import httpx
import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from multigents.api import create_app
from multigents.config import Settings
from multigents.storage import InMemoryRunRepository
from multigents.worker import SequentialRunWorker


@pytest.mark.asyncio
async def test_api_run_lifecycle_sse_and_duplicate_decision_409(
    make_sample_git_repo, fake_llm_happy, fake_sandbox_fix_passes, tmp_path
):
    repo = InMemoryRunRepository()
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.db")) as cp:
        worker = SequentialRunWorker(
            repo=repo, checkpointer=cp, llm=fake_llm_happy,
            sandbox=fake_sandbox_fix_passes, runs_root=tmp_path / "runs",
        )
        await worker.start()
        app = create_app(Settings(_env_file=None), repo, worker, fake_sandbox_fix_passes, fake_llm_happy)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r = await client.post("/api/runs", json={"repo_path": str(make_sample_git_repo), "bug_report": "bug"})
            assert r.status_code == 202
            run_id = r.json()["run_id"]
            await worker.wait_idle()

            detail = (await client.get(f"/api/runs/{run_id}")).json()
            assert detail["status"] == "AWAITING_APPROVAL"

            # Concurrent duplicate APPROVE: one succeeds, second returns 409 Conflict
            d1, d2 = await asyncio.gather(
                client.post(f"/api/runs/{run_id}/decision", json={"action": "APPROVE"}),
                client.post(f"/api/runs/{run_id}/decision", json={"action": "APPROVE"}),
            )
            assert sorted([d1.status_code, d2.status_code]) == [200, 409]
        await worker.shutdown()


@pytest.mark.asyncio
async def test_decision_rehydrates_after_worker_restart_and_queue_is_sequential(
    make_sample_git_repo, fake_llm_concurrency_tracker, fake_sandbox_fix_passes, tmp_path
):
    repo = InMemoryRunRepository()
    cp_path = str(tmp_path / "cp_restart.db")
    async with AsyncSqliteSaver.from_conn_string(cp_path) as cp:
        w1 = SequentialRunWorker(
            repo=repo, checkpointer=cp, llm=fake_llm_concurrency_tracker,
            sandbox=fake_sandbox_fix_passes, runs_root=tmp_path / "runs",
        )
        await w1.start()
        app1 = create_app(Settings(_env_file=None), repo, w1, fake_sandbox_fix_passes, fake_llm_concurrency_tracker)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app1), base_url="http://test") as client:
            r1 = await client.post("/api/runs", json={"repo_path": str(make_sample_git_repo), "bug_report": "bug 1"})
            r2 = await client.post("/api/runs", json={"repo_path": str(make_sample_git_repo), "bug_report": "bug 2"})
            run1_id = r1.json()["run_id"]
            assert r2.status_code == 202
            await w1.wait_idle()
            assert fake_llm_concurrency_tracker.max_concurrent_calls == 1
            health = (await client.get("/api/health")).json()
            assert {"postgres", "docker", "ollama"} <= set(health.keys())
        await w1.shutdown()

    # Simulated backend restart with brand-new SequentialRunWorker sharing repo and checkpointer
    async with AsyncSqliteSaver.from_conn_string(cp_path) as cp2:
        w2 = SequentialRunWorker(
            repo=repo, checkpointer=cp2, llm=fake_llm_concurrency_tracker,
            sandbox=fake_sandbox_fix_passes, runs_root=tmp_path / "runs",
        )
        await w2.start()
        app2 = create_app(Settings(_env_file=None), repo, w2, fake_sandbox_fix_passes, fake_llm_concurrency_tracker)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url="http://test") as client:
            res = await client.post(f"/api/runs/{run1_id}/decision", json={"action": "APPROVE"})
            assert res.status_code == 200
            assert (await client.get(f"/api/runs/{run1_id}")).json()["status"] == "APPROVED"
        await w2.shutdown()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --directory backend pytest tests/test_api_worker.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `storage.py`, `worker.py` and `api.py`**

In `storage.py`, create Postgres DDL for `runs`, `run_events` and `benchmark_runs` alongside `InMemoryRunRepository`. In `worker.py`, use a single `asyncio.Queue` consumer (concurrency 1) and a per-`run_id` `asyncio.Lock` around `submit_decision` so duplicate/concurrent decisions cannot race (returning HTTP 409 Conflict on invalid status or in-progress decision) and any decision on a run after backend restart rehydrates cleanly from `repo` + `checkpointer`. In `api.py`, stream `TraceEvent` JSON lines via `EventSourceResponse` (replaying persisted `run_events` first so late subscribers see full history).

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --directory backend pytest tests/test_api_worker.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/src/multigents/storage.py backend/src/multigents/worker.py backend/src/multigents/api.py backend/tests/test_api_worker.py
git commit -m "feat: add Postgres persistence, sequential worker queue and FastAPI SSE API"
```

---

### Task 9: React + TypeScript Live Observability and Human-in-the-Loop Dashboard

**Files:**
- Create: `frontend/package.json`
- Create: `frontend/vite.config.ts`
- Create: `frontend/tsconfig.json`
- Create: `frontend/index.html`
- Create: `frontend/src/main.tsx`
- Create: `frontend/src/types.ts`
- Create: `frontend/src/api.ts`
- Create: `frontend/src/App.tsx`
- Create: `frontend/src/components/Sidebar.tsx`
- Create: `frontend/src/components/PipelineTimeline.tsx`
- Create: `frontend/src/components/ReviewPanel.tsx`
- Test: `frontend/src/__tests__/App.test.tsx`

**Interfaces:**
- Consumes: REST and SSE endpoints from Task 8 (`POST /api/runs`, `GET /api/runs`, `GET /api/runs/{id}`, `GET /api/runs/{id}/stream`, `POST /api/runs/{id}/decision`, `GET /api/health`, `GET /api/benchmarks`)
- Produces: Build-ready Vite React 19 + TypeScript + Tailwind SPA with 3 core views (Launcher & Queue Sidebar, Live Pipeline Graph & Failure/Recovery Timeline, Human-in-the-Loop Review Panel)

- [ ] **Step 1: Scaffold `frontend/` with Vite, React 19, TypeScript, Tailwind CSS and Vitest**

Create `frontend/package.json`, `vite.config.ts` (proxying `/api` to `http://localhost:8000`), `tsconfig.json` and `index.html`, then run `npm install` inside `frontend/`.

- [ ] **Step 2: Write failing Vitest tests in `frontend/src/__tests__/App.test.tsx`**

```tsx
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ReviewPanel } from "../components/ReviewPanel";
import { PipelineTimeline } from "../components/PipelineTimeline";

describe("Human-in-the-Loop status gating", () => {
  it("enables Approve only on AWAITING_APPROVAL and hides Approve on ESCALATED_HUMAN", () => {
    const { rerender } = render(
      <ReviewPanel status="AWAITING_APPROVAL" revisionRound={0} maxRevisionRounds={3} diff="+fix" diagnosis="root" verificationOutput="1 passed" onDecision={async () => {}} />
    );
    expect(screen.getByRole("button", { name: /approve/i })).toBeEnabled();

    rerender(
      <ReviewPanel status="ESCALATED_HUMAN" revisionRound={0} maxRevisionRounds={3} diff="" diagnosis="root" verificationOutput="failed" onDecision={async () => {}} />
    );
    expect(screen.queryByRole("button", { name: /approve/i })).toBeNull();
    expect(screen.getByRole("button", { name: /request revision/i })).toBeEnabled();
  });

  it("disables Request Revision when revisionRound reaches maxRevisionRounds and shows Resume on PAUSED_INFRA_ERROR", () => {
    const { rerender } = render(
      <ReviewPanel status="ESCALATED_HUMAN" revisionRound={3} maxRevisionRounds={3} diff="" diagnosis="root" verificationOutput="failed" onDecision={async () => {}} />
    );
    expect(screen.getByRole("button", { name: /request revision/i })).toBeDisabled();

    rerender(
      <ReviewPanel status="PAUSED_INFRA_ERROR" revisionRound={0} maxRevisionRounds={3} diff="" diagnosis="root" verificationOutput="" onDecision={async () => {}} />
    );
    expect(screen.getByRole("button", { name: /resume from checkpoint/i })).toBeEnabled();
  });

  it("renders failure classification badges in PipelineTimeline", () => {
    render(
      <PipelineTimeline
        status="ESCALATED_HUMAN"
        events={[{ node: "patch_and_verify", event_type: "PATCH_GUARD_REJECTED", message: "TEST_EDIT_FORBIDDEN", timestamp: "2026-12-06T00:00:00Z", latency_ms: 12, tokens_delta: 0 }]}
      />
    );
    expect(screen.getByText("PATCH_GUARD_REJECTED")).toBeInTheDocument();
  });
});
```

- [ ] **Step 3: Run Vitest to verify it fails**

Run: `npm --prefix frontend test -- --run`
Expected: FAIL with missing component modules

- [ ] **Step 4: Implement `types.ts`, `api.ts`, `Sidebar.tsx`, `PipelineTimeline.tsx`, `ReviewPanel.tsx` and `App.tsx`**

Implement clean developer-tool UI components wired to `/api/runs`, `/api/health`, `/api/benchmarks` and `EventSource` SSE streaming, with strict status-gated action buttons matching the spec and UK English copy throughout.

- [ ] **Step 5: Run Vitest and production TypeScript build to verify pass**

Run: `npm --prefix frontend test -- --run` and `npm --prefix frontend run build`
Expected: PASS (all Vitest suites green, `vite build` exits 0)

- [ ] **Step 6: Commit**

```bash
git add frontend/
git commit -m "feat: add React and TypeScript live observability and HITL dashboard"
```

---

### Task 10: 20-Case Python Benchmark Corpus, Evaluation Harness and README

**Files:**
- Create: `benchmarks/cases/case_01.json` through `benchmarks/cases/case_20.json` (18 genuine stdlib + pytest bugs across boundary/off-by-one, exception handling, parsing/validation, stateful caching and multi-file logic + 2 unreproducible controls)
- Create: `backend/src/multigents/eval/__init__.py`
- Create: `backend/src/multigents/eval/corpus.py`
- Create: `backend/src/multigents/eval/benchmark.py`
- Create: `README.md`
- Test: `backend/tests/test_eval_benchmark.py`

**Interfaces:**
- Consumes: `GraphDeps`, `build_graph` (`graph/builder.py`); `LLMClient` (`llm.py`); `SandboxRunner` (`sandbox.py`); `RunConfig`, `RunStatus` (`schemas.py`)
- Produces:
  - `corpus.py`: `BenchmarkCase(BaseModel)` (`case_id`, `category`, `title`, `bug_report`, `expected_reproducible: bool`, `files: dict[str, str]`, `reference_patch: dict[str, str] | None`), `load_corpus(cases_dir: Path) -> list[BenchmarkCase]`, `materialise_case_repo(case: BenchmarkCase, dest: Path) -> Path`
  - `benchmark.py`: `CaseEvalResult(BaseModel)`, `BenchmarkSummary(BaseModel)` (`baseline_pass_rate`, `multigents_pass_rate`, `retry_recovery_rate`, `unreproducible_precision`, `unverified_patch_leakage`, `mean_latency_ms`, `mean_tokens`), `run_benchmark(cases: list[BenchmarkCase], llm: LLMClient, sandbox: SandboxRunner, output_dir: Path) -> BenchmarkSummary` plus `python -m multigents.eval.benchmark` CLI entry point

- [ ] **Step 1: Author the 20 benchmark cases in `benchmarks/cases/` and write failing tests in `backend/tests/test_eval_benchmark.py`**

```python
from pathlib import Path
import subprocess
import pytest
from multigents.eval.benchmark import run_benchmark
from multigents.eval.corpus import load_corpus, materialise_case_repo


def test_corpus_has_20_cases_with_18_failing_bugs_and_2_unreproducible_controls(tmp_path: Path):
    cases = load_corpus(Path(__file__).resolve().parents[2] / "benchmarks" / "cases")
    assert len(cases) == 20
    reproducible = [c for c in cases if c.expected_reproducible]
    controls = [c for c in cases if not c.expected_reproducible]
    assert len(reproducible) == 18
    assert len(controls) == 2

    for case in cases:
        repo = materialise_case_repo(case, tmp_path / case.case_id)
        proc = subprocess.run(["pytest", "-q"], cwd=repo, capture_output=True, text=True)
        if case.expected_reproducible:
            assert proc.returncode != 0, f"{case.case_id} should fail baseline pytest"
        else:
            assert proc.returncode == 0, f"{case.case_id} control should pass baseline pytest"


@pytest.mark.asyncio
async def test_benchmark_runner_computes_metrics_and_writes_json_and_markdown(
    fake_llm_benchmark, fake_sandbox_benchmark, tmp_path: Path
):
    cases = load_corpus(Path(__file__).resolve().parents[2] / "benchmarks" / "cases")[:4]
    summary = await run_benchmark(cases, fake_llm_benchmark, fake_sandbox_benchmark, tmp_path / "out")
    assert summary.unverified_patch_leakage == 0.0
    assert (tmp_path / "out" / "benchmark_results.json").exists()
    assert (tmp_path / "out" / "benchmark_report.md").exists()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --directory backend pytest tests/test_eval_benchmark.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `eval/corpus.py`, `eval/benchmark.py` and `README.md`**

In `corpus.py`, load all 20 JSON cases and materialise each into a clean Git repository (`git init`, `git add .`, `git commit -m "init"`). In `benchmark.py`, execute both Single-Shot Baseline and MultiGents Pipeline for each case, compute all required metrics (`baseline_pass_rate`, `multigents_pass_rate`, `retry_recovery_rate`, `unreproducible_precision`, `unverified_patch_leakage`, `mean_latency_ms`, `mean_tokens`) and write `benchmark_results.json` plus `benchmark_report.md`. Write a concise, UK-English `README.md` documenting architecture, failure-handling matrix, local Ollama + Docker quickstart and how to run tests and benchmarks.

- [ ] **Step 4: Run full backend and frontend verification suite**

Run: `uv run --directory backend pytest -v`, `uv run --directory backend ruff check src tests`, and `npm --prefix frontend test -- --run`
Expected: PASS (100% green across unit, fault-injection, API, eval and frontend suites)

- [ ] **Step 5: Commit**

```bash
git add benchmarks/cases/ backend/src/multigents/eval/ backend/tests/test_eval_benchmark.py README.md
git commit -m "feat: add 20-case benchmark corpus, evaluation harness and README"
```
