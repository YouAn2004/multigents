# VeriPatch Design Specification

## 1. Overview, Intent and Sizing

**Proposed Project Name:** VeriPatch (proposed working name that can be changed at any time)

**Sizing:** Full project, scoped tightly to a shippable, tested and benchmarked v1 within 1 to 2 weeks.

**Intent and Motivation**

VeriPatch is a self-hosted, resilient multi-agent bug triage and verified patch pipeline for Python repositories. It runs locally through Ollama with explicit agent failure handling, durable PostgreSQL checkpointing, containerised test execution, live Server-Sent Events (SSE) observability, human-in-the-loop approval and a reproducible evaluation suite.

The project is built to fill the stateful agentic orchestration gap on an AI/ML and Software Engineering internship resume targeting mid-January 2027 roles in Kuala Lumpur, Selangor and Penang. It complements existing work in enterprise RAG (`handbook-desk`), bioacoustic ML and IoT microservices (`TermaGuard.AI`), and TinyML (`Edge-AI Fall Detection`), demonstrating production software engineering rigour applied to multi-agent LLM systems.

---

## 2. Goals, Non-Goals and Anti-Goals

### Goals

1. Implement a typed LangGraph state machine (`prepare_workspace -> triage_agent -> planner_agent -> coder_agent -> patch_and_verify -> recovery_router -> human_gate -> finalize_export`) backed by durable PostgreSQL checkpointing.
2. Provide first-class failure handling across all seven failure classes (infrastructure outage, structured output violation, unreproducible bug, patch or scope guard violation, verification failure, loop or budget exhaustion, and sandbox timeout or crash) backed by automated fault-injection tests.
3. Run 100% locally via Ollama (`qwen2.5:7b` already installed and `qwen2.5-coder:7b` recommended as an optional drop-in), while keeping the LLM client pluggable for any OpenAI-compatible API through environment variables.
4. Execute untrusted patched code inside an isolated ephemeral Docker sandbox (`--network none`, strict memory, CPU, PID and timeout limits, non-root user and allowlisted commands only).
5. Deliver a focused React and TypeScript web dashboard with live SSE node transitions, a failure and recovery timeline, unified diff preview, test logs and Approve, Request Revision, Reject and Resume controls.
6. Build a quantitative benchmark harness containing 20 seeded Python mini-repo bug cases (including 2 unreproducible control cases) comparing a Single-Shot LLM baseline against the VeriPatch Verified Multi-Agent Loop.

### Non-Goals (v1)

- Live GitHub App integrations, webhooks or automatic remote Pull Request creation. Version 1 exports a verified `.patch` artifact and optionally creates a new local Git branch `veripatch/<run_id>` after human approval.
- Non-Python repositories or test runners. Version 1 supports Python repositories using `pytest` and `ruff`.
- Multi-user authentication, role-based access control or cloud multi-tenant hosting. Version 1 is a single-operator local deployment orchestrated with Docker Compose.
- Arbitrary LLM shell access or runtime `pip install` inside the sandbox. All sandbox commands are strictly allowlisted and executed offline.

### Anti-Goals

- Mutating the user's original Git repository before explicit human approval, or leaving dirty working trees or orphaned Docker containers when an agent fails.
- Swallowing exceptions or hiding retry causes so the user cannot see why a node failed and how the router responded.
- Prompting a local 7B model to hand-write brittle line-numbered unified diffs.
- Inflating benchmark metrics with trivial syntax typos or permitting agents to edit `tests/` to bypass failing assertions.

---

## 3. Hardware and Environment Constraints

- **Host Machine:** Windows workstation with an NVIDIA GeForce RTX 3060 Laptop GPU (~6 GB VRAM) and 16 GB system RAM. Python 3.12, `uv`, Docker 29.5, Node 24, Git and Ollama (`qwen2.5:7b`) are already installed.
- **Local Runtime Topology (Design Call):** The FastAPI backend runs natively on the Windows host via `uv` and talks directly to native Ollama (`http://localhost:11434`) and local Git repositories, while PostgreSQL 16 runs via Docker Compose and ephemeral `veripatch-sandbox:latest` containers are launched via the host Docker daemon. Running the backend natively avoids brittle Docker-out-of-Docker Windows bind-mount path translation when staging arbitrary local repositories.
- **Sequential LLM Execution:** Local 7B inference must run sequentially through a worker queue with concurrency 1 by default so Ollama does not thrash VRAM or RAM across parallel runs.
- **Compact Context Budget:** Every agent prompt targets under 8,000 tokens per call by passing deterministic, line-numbered file slices rather than dumping entire repositories.
- **Zero Paid API Dependency:** The entire application, benchmark suite and fault-injection tests must run offline with local Ollama, with optional OpenAI-compatible provider configuration via environment variables.

---

## 4. Approaches Considered and Selected

| Approach | Summary | Trade-Offs | Decision |
|---|---|---|---|
| **Approach A: Deterministic LangGraph State Machine + Failure-Recovery Matrix + Web Dashboard** | Fixed typed LangGraph nodes with Pydantic search-and-replace edits, explicit Recovery Router, Postgres checkpointing, Docker sandbox and React/TypeScript SSE UI. | Requires upfront schema and router design plus local Docker. Delivers high reliability on local 7B Ollama models, provable failure recovery and strong full-stack and AI demonstration value. | **Selected** |
| **Approach B: Supervisor + Free-Form ReAct Sub-Agents over MCP** | Central Supervisor delegating open-ended tool loops to ReAct sub-agents backed by a standalone Model Context Protocol server. | Adds MCP keyword appeal, but open-ended ReAct tool loops suffer higher context drift and lower patch reliability on 7B local models within a 1 to 2 week timeline. | Rejected |
| **Approach C: Resilient Core Engine + CLI and API Only** | Identical LangGraph engine, failure matrix and Docker sandbox exposed only via FastAPI and a CLI without a web dashboard. | Fastest path to shipping the engine, but weaker visual impact for recruiters, README demos and full-stack SWE interviews. | Rejected |

---

## 5. System Architecture and Data Contracts

### 5.1 Repository Isolation Model

Each run accepts a local Git repository path (or a built-in benchmark case identifier), a plain-text bug report or CI log, an optional allowlisted `test_command` (defaulting to `pytest -q`), optional `allow_test_edits` (defaulting to `False`, immutable to all agents), an optional `sandbox_image` override (defaulting to `veripatch-sandbox:latest`) and optional budget overrides.

During `prepare_workspace`, the backend copies or clones the repository into an isolated staging directory at `data/runs/<run_id>/workspace` and records `base_commit`. The original repository is never modified during triage, planning, coding or verification. Only after explicit human `APPROVE` does `finalize_export` write `data/runs/<run_id>/verified.patch` and optionally create a new local branch `veripatch/<run_id>` in the source repository without touching `main` or `master`.

### 5.2 Docker Sandbox Architecture

A prebuilt image (`veripatch-sandbox:latest`) extends `python:3.12-slim` with `pytest`, `ruff`, `git` and a non-root user `runner`. **Target Repository Dependency Scope (Design Call):** All 20 built-in benchmark cases use only the Python standard library and `pytest`, while operators running external local repositories with third-party dependencies may supply a prebuilt custom `sandbox_image` in the run configuration instead of running `pip install` online. Every test or lint run executes in a fresh ephemeral container with strict isolation flags.

- **Network:** `--network none`
- **Resources:** `--memory 512m`, `--cpus 1.0`, `--pids-limit 128`
- **Filesystem:** `--read-only` root filesystem with `--tmpfs /tmp:size=64m`
- **Workspace Mount:** Mounted read-only at `/workspace` during Triage and read-write at `/workspace` during Verification
- **Timeout and Cleanup:** Enforced on the host (`sandbox_timeout_sec`, default 30 seconds) with guaranteed container stop and force-removal inside a `finally` block
- **Command Allowlist:** Only validated `pytest` commands (no shell metacharacters, no pipes, no subshells) and `ruff check` on edited file paths are permitted

### 5.3 Structured Patch Format and Deterministic Patch Guard

To maintain reliability on local 7B models, the Coder Agent never writes raw unified diffs. Instead, it outputs a strict Pydantic `PatchProposal` containing exact search-and-replace blocks.

```python
class SearchReplaceEdit(BaseModel):
    file_path: str
    search_block: str
    replace_block: str
    rationale: str

class PatchProposal(BaseModel):
    summary: str
    edits: list[SearchReplaceEdit]
```

Before touching any file in the isolated workspace, a deterministic Python **Patch Guard** validates four invariants.

1. **Path Safety:** Every `file_path` must be a normalised relative POSIX path inside the workspace with no `..` traversal, no absolute paths and no `.git/` edits.
2. **Scope Lock (Design Call):** Every `file_path` must appear in `plan.allowed_files`. Edits under `tests/` are rejected unless the operator explicitly set `run_config.allow_test_edits = True` at run creation (default `False`). LLM agents can never modify `allow_test_edits`.
3. **Unique Anchor Match:** Each `search_block` must occur **exactly once** in its target file. Zero occurrences produce `PATCH_NOT_FOUND` and multiple occurrences produce `PATCH_AMBIGUOUS`.
4. **Loop Detection:** After computing the candidate edit in memory, the guard generates a canonical SHA-256 `patch_hash` of the resulting unified diff and rejects it with `DUPLICATE_PATCH_LOOP` if it already exists in `attempted_patch_hashes`.

Only when all checks pass does the node reset the workspace (`git checkout -- .`), apply edits atomically, capture `git diff` and invoke the Docker sandbox.

### 5.4 LangGraph State Schema and Node Topology

#### Lifecycle Status Enum

`QUEUED`, `RUNNING`, `AWAITING_APPROVAL`, `APPROVED`, `REJECTED`, `PAUSED_INFRA_ERROR`, `UNREPRODUCIBLE`, `ESCALATED_HUMAN`

#### PipelineState Fields

- **Identifiers and Config:** `run_id`, `thread_id`, `repo_path`, `workspace_path`, `base_commit`, `bug_report`, `test_command`, `allow_test_edits`, `sandbox_image`, `budget`
- **Budget Defaults:** `max_repair_attempts = 3`, `max_schema_retries = 2`, `max_infra_retries = 3`, `max_revision_rounds = 3`, `max_total_tokens = 40000`, `sandbox_timeout_sec = 30`
- **Stage Outputs:** `triage_report`, `plan`, `current_patch`, `current_diff`, `verification_result`, `human_decision`
- **Counters and History:** `repair_attempt`, `schema_retry_count`, `infra_retry_count`, `revision_round`, `tokens_used`, `attempted_patch_hashes`, `attempt_history`
- **Failure and Audit State:** `status`, `last_error` (`AgentError | None`), `events` (append-only list of typed `TraceEvent` entries streamed via SSE)

#### Graph Nodes

1. **`prepare_workspace` (Deterministic):** Clones or copies the target repository into `data/runs/<run_id>/workspace`, verifies clean Git status and captures `base_commit`.
2. **`triage_agent` (Sandbox + LLM):** Runs the baseline `test_command` in a read-only sandbox. If `exit_code == 0`, sets status to `UNREPRODUCIBLE` and stops without calling downstream agents. Otherwise, collects a bounded repository file tree, the truncated failing traceback and relevant source slices, then calls Ollama to emit a typed `TriageReport` (failing test IDs, implicated files and symptom summary).
3. **`planner_agent` (LLM):** Consumes `TriageReport` and line-numbered snippets of implicated files to emit a typed `FixPlan` (`root_cause`, `allowed_files`, `strategy` and `risk_level`).
4. **`coder_agent` (LLM):** Consumes `FixPlan`, exact contents of `allowed_files` and any previous `VerificationResult`, Patch Guard error or human revision feedback to emit a typed `PatchProposal`.
5. **`patch_and_verify` (Deterministic):** Runs Patch Guard, resets the workspace to `base_commit`, applies edits atomically, captures unified `git diff`, runs `ruff check` on modified files and `pytest` inside the Docker sandbox, and emits `VerificationResult` (`passed`, `pytest_output`, `ruff_output`, `duration_ms`, `exit_code`, `timed_out`).
6. **`recovery_router` (Deterministic):** Classifies any `last_error`, evaluates `VerificationResult` and budget counters, and routes to the next stage, a bounded retry, a durable `PAUSED_INFRA_ERROR` checkpoint or `ESCALATED_HUMAN`.
7. **`human_gate` (LangGraph `interrupt()`):** Persists state to PostgreSQL (`langgraph-checkpoint-postgres`) and pauses execution when awaiting approval (`AWAITING_APPROVAL`), human intervention (`ESCALATED_HUMAN`) or recovery after outage (`PAUSED_INFRA_ERROR`). Resumes via `Command(resume=HumanAction(...))` with strict status-gated transitions (**Design Call**).
   - From `AWAITING_APPROVAL`: permits `APPROVE`, `REJECT` or `REVISE(feedback)`.
   - From `ESCALATED_HUMAN`: permits `REJECT` or `REVISE(feedback)` (never `APPROVE`, preserving 0% unverified patch leakage).
   - From `PAUSED_INFRA_ERROR`: permits `RETRY_FROM_CHECKPOINT` (resets `infra_retry_count` to `0` and retries the failed node) or `REJECT`.
   - **Revision Budget Policy (Design Call):** Submitting `REVISE(feedback)` increments `revision_round` (up to `max_revision_rounds = 3`), resets `repair_attempt` to `0`, clears `attempted_patch_hashes` for the new human guidance, extends `max_total_tokens` by `20000` if the token budget was previously exhausted and routes back to `coder_agent`. Once `revision_round >= max_revision_rounds`, `REVISE` is disabled in both the API and UI.
8. **`finalize_export` (Deterministic):** Runs only after `APPROVE` on a verified passing patch. Writes `data/runs/<run_id>/verified.patch`, optionally creates branch `veripatch/<run_id>` in the target repository and marks the run `APPROVED`.

---

## 6. First-Class Agent Failure-Handling Matrix

Every node catches LLM, parsing, tool and sandbox exceptions and wraps them into a typed `AgentError(node, error_type, message, recoverable, details)` rather than crashing the worker process. The `recovery_router` enforces the deterministic policies below.

| Failure Class | Trigger Example | Detection Mechanism | Automated Recovery Policy | Escalation or Terminal State |
|---|---|---|---|---|
| **1. Infra / LLM Unavailability** | Ollama stopped, connection refused, HTTP 5xx, read timeout, VRAM OOM | Typed HTTP client timeout or status exception | Exponential backoff (`1s`, `2s`, `4s`) up to `max_infra_retries` (default 3) | Checkpoint saved with status `PAUSED_INFRA_ERROR`. Operator resumes from the exact failed node once Ollama recovers |
| **2. Structured Output / Schema Violation** | Truncated JSON, missing field, invalid type from 7B model | Pydantic `ValidationError` or JSON parser failure | Self-correction retry up to `max_schema_retries` (default 2) injecting exact validation error and raw output into a repair prompt | Transitions to `ESCALATED_HUMAN` with raw model output and validation trace |
| **3. Unreproducible Bug** | Baseline `pytest` already passes (`exit_code == 0`) or target test missing | Deterministic baseline sandbox execution in `triage_agent` | Short-circuits immediately before invoking `planner_agent` or `coder_agent` | Clean terminal status `UNREPRODUCIBLE` with baseline test log |
| **4. Patch Apply / Scope Guard Violation** | `search_block` missing or ambiguous, path outside `allowed_files`, edit in `tests/` | Deterministic Patch Guard before file mutation | Rejects patch without modifying workspace. Routes back to `coder_agent` with exact mismatch reason and refreshed snippet (increments `repair_attempt`) | Once `repair_attempt >= max_repair_attempts`, transitions to `ESCALATED_HUMAN` |
| **5. Verification Failure (Pytest / Ruff)** | Unit tests fail or `ruff` flags syntax or lint errors | Non-zero sandbox exit code in `patch_and_verify` | Resets workspace to `base_commit` and feeds truncated traceback plus lint errors back to `coder_agent` up to `max_repair_attempts` (default 3) | Rolls back workspace and transitions to `ESCALATED_HUMAN` with complete attempt history |
| **6. Oscillating Loop / Token Budget Exhausted** | Coder proposes a previously tried `patch_hash`, or `tokens_used >= max_total_tokens` | SHA-256 `patch_hash` set lookup and cumulative token counter | Immediately halts retries to prevent wasted inference and rolls back workspace | Transitions to `ESCALATED_HUMAN` detailing the duplicate patch or budget cap |
| **7. Sandbox Timeout / Container Crash** | Patch introduces infinite loop, container OOM (`137`) or Docker daemon unreachable | Host-side timeout or Docker SDK exception | Stops and force-removes container and resets workspace. Patch-induced timeout feeds feedback to `coder_agent` within `max_repair_attempts`. Docker daemon outage pauses cleanly | `ESCALATED_HUMAN` (patch timeout) or `PAUSED_INFRA_ERROR` (Docker outage) with container diagnostics |

### Workspace Safety Invariant

Under every failure class above, the original target repository remains completely untouched, ephemeral Docker containers are removed in a `finally` block and the isolated run workspace is reset cleanly to `base_commit` before any retry or escalation.

---

## 7. Backend API, Persistence and Web Dashboard

### Backend and Persistence

- **Stack:** Python 3.12 (`uv`), FastAPI, LangGraph, `langgraph-checkpoint-postgres` (PostgreSQL 16 via Docker Compose, plus an in-memory or SQLite checkpointer option for fast unit tests), `pydantic-settings`, `httpx` and the Docker Python SDK.
- **Database Tables:** PostgreSQL stores LangGraph checkpoints for durable resume across restarts alongside application tables (`runs`, `run_events`, `benchmark_runs`) for querying history, failure classifications and metrics.
- **Worker Queue:** An in-process `asyncio.Queue` with concurrency 1 executes queued runs sequentially so local Ollama inference remains stable on 6 GB VRAM.
- **API Endpoints:**
  - `POST /api/runs` creates and enqueues a new triage and patch run.
  - `GET /api/runs` lists recent runs with status, model, token usage and duration.
  - `GET /api/runs/{run_id}` returns full run state, diagnosis, diff, attempt history and failure log.
  - `GET /api/runs/{run_id}/stream` streams real-time `TraceEvent` updates over SSE.
  - `POST /api/runs/{run_id}/decision` submits `APPROVE`, `REJECT`, `REVISE` (with optional feedback text) or `RESUME` (from `PAUSED_INFRA_ERROR`).
  - `GET /api/health` checks PostgreSQL connectivity, Docker daemon readiness and Ollama availability with the configured model.

### Frontend Web Dashboard

- **Stack:** React 19, TypeScript, Vite and Tailwind CSS.
- **Core Views:**
  1. **Run Launcher and Queue Sidebar:** Allows selecting a built-in benchmark case or local repository path, entering a bug report or CI log, adjusting budget settings, checking live service health badges (Ollama, Docker, Postgres) and switching between runs.
  2. **Live Pipeline Graph and Failure/Recovery Timeline:** Displays the active state machine nodes (`Triage`, `Planner`, `Coder`, `Verifier`, `Human Gate`) updating live over SSE, paired with an audit log highlighting retries, error classifications (such as `SCHEMA_RETRY`, `PATCH_GUARD_REJECTED`, `LOOP_DETECTED` and `PAUSED_INFRA_ERROR`), per-node latency and token usage.
  3. **Human-in-the-Loop Review Panel:** Presents the Planner diagnosis, unified diff preview, `pytest` and `ruff` verification output, and action buttons (**Approve & Export Patch**, **Request Revision**, **Reject** and **Resume from Checkpoint**).

---

## 8. Evaluation and Fault-Injection Verification Strategy

### Repair Benchmark Suite (`benchmarks/cases/`)

The repository includes 20 self-contained Python mini-repo bug cases spanning boundary and off-by-one bugs, exception and edge-case handling, data parsing and validation, stateful caching defects, multi-file logic bugs and 2 intentionally unreproducible control cases.

A CLI harness (`uv run python -m veripatch.eval.benchmark`) executes two modes using the same local Ollama model and outputs reproducible JSON and Markdown tables.

- **Single-Shot Baseline:** One LLM call given the bug report and relevant files, followed by direct patch application and `pytest` verification.
- **VeriPatch Pipeline:** Full multi-agent verified graph with Patch Guard, bounded retries and failure recovery.

**Reported Metrics:** Pass Rate (Baseline vs VeriPatch), Retry Recovery Rate (cases solved on attempts 2 to 3 after failing attempt 1), Unreproducible Control Precision, Unverified Patch Leakage (target 0%), Mean Latency and Token Usage.

### Fault-Injection Test Suite (`tests/fault_injection/`)

An automated Pytest suite uses deterministic mock LLM and sandbox adapters to inject every failure class in Section 6 without requiring live Ollama inference in CI.

- Ollama HTTP 503 and timeout mid-run, verifying exponential backoff, `PAUSED_INFRA_ERROR` checkpoint persistence across a simulated restart and clean resume from the failed node.
- Malformed JSON twice followed by valid JSON (verifying self-correction) and malformed JSON exceeding `max_schema_retries` (verifying `ESCALATED_HUMAN`).
- Patch Guard rejections for path traversal, edits outside `allowed_files`, edits to `tests/` and ambiguous `search_block` matches.
- Duplicate `patch_hash` oscillation and `max_total_tokens` exhaustion.
- Patch-induced infinite loop triggering sandbox timeout, verifying container force-removal and clean workspace rollback.
- Unreproducible bug short-circuit verifying zero calls to `planner_agent` or `coder_agent`.

---

## 9. What Is Left to the Builder

- Internal Python module organisation inside `backend/src/veripatch/` and React component structure inside `frontend/src/`.
- Visual styling, colour palette and typography details for the web dashboard (keeping a clean, technical developer-tool aesthetic).
- Prompt wording iteration against `qwen2.5:7b` and `qwen2.5-coder:7b` during benchmark tuning.
- Specific Docker Compose port mappings and `.env.example` default values.
