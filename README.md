# MultiGents

MultiGents is a self-hosted multi-agent bug triage and verified patch pipeline built for local execution on Windows. It pairs a deterministic 8-node LangGraph state machine with local Ollama inference, an offline Docker verification sandbox, PostgreSQL checkpoint persistence and a React TypeScript live trace dashboard.

## Overview

- **Deterministic LangGraph State Machine:** Coordinates workspace staging, baseline triage, repair planning, search-and-replace coding, sandbox verification, typed failure routing, human-in-the-loop approval and patch export across isolated run directories (`data/runs/<run_id>`).
- **Local Ollama Inference:** Calls an OpenAI-compatible chat completions endpoint (`OLLAMA_BASE_URL`, default `http://localhost:11434`) with JSON mode, `temperature=0.0`, character-budgeted file slicing and automatic schema repair retries.
- **Offline Docker Sandbox:** Executes `ruff check` and allowlisted `pytest` commands inside ephemeral `multigents-sandbox:latest` containers with `network_mode="none"`, read-only root filesystem, `512m` memory cap, `1` CPU and non-root `runner` user.
- **PostgreSQL Checkpointing & Sequential Worker:** Persists run metadata and LangGraph checkpoints via `AsyncPostgresSaver`, running queued jobs sequentially (`worker_concurrency=1`) while streaming `TraceEvent` updates over Server-Sent Events (SSE).
- **React/TypeScript SSE Dashboard:** Provides run submission, live 8-node pipeline timeline, unified diff inspection, attempt history and gated operator controls (`APPROVE`, `REVISE`, `REJECT`, `RETRY_FROM_CHECKPOINT`).

## Architecture & 8-Node Workflow

```mermaid
flowchart TD
    START([START]) --> prepare_workspace
    prepare_workspace -->|ok| triage_agent
    prepare_workspace -->|workspace error| human_gate

    triage_agent -->|baseline passes| END_UNREPRO([END: UNREPRODUCIBLE])
    triage_agent -->|error| recovery_router
    triage_agent -->|triage ok| planner_agent

    planner_agent -->|error| recovery_router
    planner_agent -->|plan ok| coder_agent

    coder_agent -->|error| recovery_router
    coder_agent -->|proposal ok| patch_and_verify

    patch_and_verify -->|ruff + pytest pass| human_gate
    patch_and_verify -->|error| recovery_router

    recovery_router -->|retryable within budget| coder_agent
    recovery_router -->|infra pause / escalated| human_gate

    human_gate -->|APPROVE| finalize_export
    human_gate -->|REVISE| coder_agent
    human_gate -->|RETRY_FROM_CHECKPOINT| failed_node["failed_node (exact paused node)"]
    human_gate -->|REJECT| END_REJECT([END: REJECTED])

    finalize_export -->|exported| END_OK([END: APPROVED])
    finalize_export -->|export error| human_gate
```

### Node Responsibilities

1. **`prepare_workspace`**: Clones only the clean `HEAD` commit of the target Git repository into `data/runs/<run_id>/workspace`, leaving the source repository untouched.
2. **`triage_agent`**: Runs the baseline `pytest` command in a read-only sandbox container; exits cleanly with `UNREPRODUCIBLE` if tests already pass, otherwise produces a `TriageReport`.
3. **`planner_agent`**: Analyses implicated files and produces a `FixPlan` specifying `root_cause`, `allowed_files`, `strategy` and `risk_level`.
4. **`coder_agent`**: Produces a `PatchProposal` of exact `SearchReplaceEdit` blocks restricted to `allowed_files`, incorporating prior verification or operator feedback.
5. **`patch_and_verify`**: Runs the deterministic Patch Guard in memory, detects duplicate diffs via SHA-256, applies edits atomically and verifies with `ruff check` and `pytest`.
6. **`recovery_router`**: Classifies `AgentError` payloads and either routes back to `coder_agent` within budget or pauses/escalates to `human_gate`.
7. **`human_gate`**: Interrupts execution and validates operator actions (`APPROVE`, `REVISE`, `REJECT`, `RETRY_FROM_CHECKPOINT`) against the current `RunStatus` and revision cap.
8. **`finalize_export`**: Writes `data/runs/<run_id>/verified.patch` and optionally fetches a `multigents/<run_id>` branch into the source repository without altering `main` or the working tree.

## First-Class 7-Class Agent Failure-Handling Matrix

| Failure Class | Error Type(s) | Recovery Behaviour | Resulting Run Status |
| --- | --- | --- | --- |
| 1. Infrastructure Outage | `INFRA_LLM_UNAVAILABLE`, `INFRA_DOCKER_UNAVAILABLE` | LLM calls retry in-node with exponential backoff (`max_infra_retries`); persistent outage pauses at `human_gate` for `RETRY_FROM_CHECKPOINT` or `REJECT`. | `PAUSED_INFRA_ERROR` |
| 2. Schema Violation | `SCHEMA_VIOLATION` | Re-prompts the LLM with validation diagnostics up to `max_schema_retries`; persistent failure escalates to operator. | `ESCALATED_HUMAN` |
| 3. Patch Guard Rejection | `PATCH_GUARD_REJECTED` | Rejects unsafe paths, test edits (unless allowed), out-of-scope files or non-unique/missing search blocks; resets workspace and retries `coder_agent` within `max_repair_attempts`. | `RUNNING` -> `ESCALATED_HUMAN` if exhausted |
| 4. Verification Failure | `VERIFICATION_FAILED` | Resets workspace on `ruff` or `pytest` failure and feeds truncated logs back to `coder_agent` within `max_repair_attempts`. | `RUNNING` -> `ESCALATED_HUMAN` if exhausted |
| 5. Sandbox Timeout | `SANDBOX_TIMEOUT` | Kills and removes timed-out container (`exit_code=124`), resets workspace and retries `coder_agent` within `max_repair_attempts`. | `RUNNING` -> `ESCALATED_HUMAN` if exhausted |
| 6. Duplicate Patch Loop | `DUPLICATE_PATCH_LOOP` | Detects repeated canonical diff SHA-256 hashes in `attempted_patch_hashes` and halts retries immediately. | `ESCALATED_HUMAN` |
| 7. Token Ceiling & Unreproducible Baseline | `TOKEN_BUDGET_EXHAUSTED`, `UNREPRODUCIBLE` | Halts LLM calls at `max_total_tokens` (operator `REVISE` extends budget by 20,000 tokens); exits immediately when baseline tests pass. | `ESCALATED_HUMAN` / `UNREPRODUCIBLE` |

## Local Quickstart (Windows + PowerShell)

### Prerequisites

- Python 3.12+ and [`uv`](https://docs.astral.sh/uv/)
- Docker Desktop (running)
- Node.js 20+ and `npm`
- [Ollama](https://ollama.com/) with a local model pulled (for example `qwen2.5:7b`)

### 1. Environment Configuration

```powershell
Copy-Item .env.example .env
```

Default `.env` values target local Ollama (`http://localhost:11434`, model `qwen2.5:7b`), local PostgreSQL (`postgresql://multigents:multigents@localhost:5433/multigents`) and `multigents-sandbox:latest`.

### 2. Start PostgreSQL & Build the Offline Sandbox Image

```powershell
docker compose up -d
docker build -t multigents-sandbox:latest sandbox/
```

### 3. Pull & Start Ollama Model

```powershell
ollama pull qwen2.5:7b
```

### 4. Install Dependencies & Start the Backend API

```powershell
uv sync --directory backend
uv run --directory backend python -m multigents.api
```

On Windows, `python -m multigents.api` automatically configures `asyncio:SelectorEventLoop` required by `psycopg` async pooling and starts FastAPI on `http://127.0.0.1:8000`.

### 5. Start the Frontend Dashboard

```powershell
cd frontend
npm install
npm run dev
```

Open the Vite development URL shown in the terminal (default `http://localhost:5173`) to submit runs, monitor SSE trace events and approve verified patches.

## Running Tests & CI

GitHub Actions CI (`.github/workflows/ci.yml`) runs 110 automated tests (99 backend Pytest tests including the 8-scenario fault-injection suite, Ruff linting, 11 frontend Vitest tests and the TypeScript/Vite production build) on every push and pull request.

### Backend Unit, Graph & Evaluation Tests

```powershell
uv run --directory backend pytest -v
```

### Fault-Injection Suite (8 Failure Scenarios)

```powershell
uv run --directory backend pytest tests/fault_injection/test_failure_matrix.py -v
```

### Backend Linter

```powershell
uv run --directory backend ruff check src tests
```

### Frontend Vitest Suite & Production Build

```powershell
cd frontend
npm test -- --run
npm run build
```

## Running the 20-Case Benchmark CLI

The corpus under `benchmarks/cases/` contains 18 deterministic Python standard-library bug cases across 5 defect categories plus 2 unreproducible control cases.

```powershell
uv run --directory backend python -m multigents.eval.benchmark --cases ../benchmarks/cases --output ../data/benchmarks
```

Supported flags:

- `--cases`: Path to the directory of `case_*.json` files (default `../benchmarks/cases`).
- `--output`: Output directory for `benchmark_results.json` and `benchmark_report.md` (default `../data/benchmarks`).
- `--limit`: Optional cap on the number of cases executed (for example `--limit 5`).
- `--model`: Optional Ollama/OpenAI-compatible model override (for example `--model qwen2.5-coder:7b`).

### Live 20-Case Benchmark Results (`qwen2.5-coder:7b`)

Measured 100% locally on an NVIDIA RTX 3060 Laptop GPU (6 GB VRAM) using local Ollama (`qwen2.5-coder:7b`) and offline Docker sandboxes (`multigents-sandbox:latest`), comparing a single-shot LLM baseline against the full MultiGents verified loop across all 20 seeded Python repositories (18 reproducible bugs across 5 defect categories plus 2 unreproducible controls):

| Metric | Result |
| --- | --- |
| Single-shot baseline pass rate (18 bugs) | 22.2% (4/18) |
| MultiGents verified pass rate (18 bugs) | 38.9% (7/18, +16.7 pp / 1.75x lift) |
| Boundary / off-by-one category pass rate | 100.0% (4/4) |
| Stateful data structures category pass rate | 66.7% (2/3, including retry recovery on `case_13`) |
| Retry recovery rate | 8.3% |
| Unreproducible control precision (2 controls) | 100.0% (2/2 short-circuited in 1.1 s with 0 LLM tokens) |
| Unverified patch leakage | 0.0% (all unresolved cases safely escalated to `ESCALATED_HUMAN`) |
| Mean latency per case | 31.6 s |
| Mean tokens per case | 2,826 |
