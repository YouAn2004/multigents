"""Automated benchmark evaluation harness comparing Single-Shot Baseline vs MultiGents."""

import argparse
import asyncio
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel

from multigents.config import get_settings
from multigents.eval.corpus import BenchmarkCase, load_corpus, materialise_case_repo
from multigents.graph.builder import GraphDeps, build_graph
from multigents.llm import LLMClient, LLMInfraError, LLMSchemaError, OllamaOpenAIClient
from multigents.patch_guard import PatchGuardError, validate_and_apply_patch
from multigents.prompts import build_coder_prompt, slice_file_with_lines
from multigents.sandbox import DockerSandboxRunner, SandboxInfraError, SandboxResult, SandboxRunner
from multigents.schemas import (
    FixPlan,
    PatchProposal,
    PipelineState,
    RunConfig,
    RunStatus,
)
from multigents.workspace import WorkspaceError, prepare_workspace, reset_workspace


class CaseEvalResult(BaseModel):
    """Per-case evaluation metrics comparing single-shot baseline and MultiGents."""

    case_id: str
    category: str
    expected_reproducible: bool
    baseline_passed: bool
    multigents_passed: bool
    multigents_status: RunStatus
    attempts_used: int
    recovered_on_retry: bool
    unverified_leak: bool
    latency_ms: int
    tokens_used: int


class BenchmarkSummary(BaseModel):
    """Aggregated evaluation summary across all executed benchmark cases."""

    total_cases: int
    reproducible_cases: int
    control_cases: int
    baseline_pass_rate: float
    multigents_pass_rate: float
    retry_recovery_rate: float
    unreproducible_precision: float
    unverified_patch_leakage: float
    mean_latency_ms: float
    mean_tokens: float
    results: list[CaseEvalResult]


def _select_source_files(case: BenchmarkCase) -> list[str]:
    """Return sorted relative non-test Python files from a benchmark case."""
    source_files: list[str] = []
    for rel_path in sorted(case.files.keys()):
        norm = rel_path.replace("\\", "/")
        parts = norm.split("/")
        basename = parts[-1].lower()
        is_test = (
            any(part.lower() == "tests" for part in parts[:-1])
            or basename.startswith("test_")
            or basename.endswith("_test.py")
        )
        if norm.endswith(".py") and not is_test and basename != "__init__.py":
            source_files.append(norm)
    return source_files


async def _run_single_shot_baseline(
    case: BenchmarkCase,
    repo_dir: Path,
    baseline_run_dir: Path,
    llm: LLMClient,
    sandbox: SandboxRunner,
) -> bool:
    """Execute one LLM PatchProposal call, apply edits directly and run pytest once."""
    try:
        ws_info = prepare_workspace(repo_dir, baseline_run_dir)
    except WorkspaceError:
        return False

    source_files = _select_source_files(case)
    if not source_files:
        return False

    file_contents: dict[str, str] = {}
    for rel_path in source_files:
        target = ws_info.workspace_path / rel_path
        if target.is_file():
            file_contents[rel_path] = slice_file_with_lines(target, max_chars=8000)

    plan = FixPlan(
        root_cause=case.bug_report,
        allowed_files=source_files,
        strategy="Apply a minimal single-shot edit to resolve the reported defect.",
        risk_level="medium",
    )
    sys_prompt, usr_prompt = build_coder_prompt(
        plan=plan,
        allowed_file_contents=file_contents,
        feedback=None,
    )

    try:
        response = await llm.generate_structured(
            system_prompt=sys_prompt,
            user_prompt=usr_prompt,
            response_model=PatchProposal,
            node_name="baseline_single_shot",
        )
    except (LLMInfraError, LLMSchemaError):
        return False

    proposal = response.parsed
    if proposal.edits:
        try:
            validate_and_apply_patch(
                workspace_path=ws_info.workspace_path,
                base_commit=ws_info.base_commit,
                proposal=proposal,
                allowed_files=source_files,
                allow_test_edits=False,
                attempted_patch_hashes=[],
            )
        except (PatchGuardError, WorkspaceError):
            reset_workspace(ws_info.workspace_path, ws_info.base_commit)
            return False
    elif case.expected_reproducible:
        return False

    try:
        pytest_res: SandboxResult = sandbox.run_pytest(
            workspace_path=ws_info.workspace_path,
            test_command="pytest -q",
            read_only=False,
            timeout_sec=30,
            image="multigents-sandbox:latest",
        )
    except SandboxInfraError:
        return False

    return pytest_res.exit_code == 0 and not pytest_res.timed_out


def _compute_summary(results: list[CaseEvalResult]) -> BenchmarkSummary:
    """Compute aggregate pass, retry-recovery, precision and leakage metrics."""
    repro_results = [r for r in results if r.expected_reproducible]
    control_results = [r for r in results if not r.expected_reproducible]

    total_cases = len(results)
    repro_count = len(repro_results)
    control_count = len(control_results)

    baseline_pass_rate = (
        sum(1 for r in repro_results if r.baseline_passed) / repro_count if repro_count else 0.0
    )
    multigents_pass_rate = (
        sum(1 for r in repro_results if r.multigents_passed) / repro_count if repro_count else 0.0
    )

    retried = [
        r
        for r in repro_results
        if r.recovered_on_retry
        or r.attempts_used > 1
        or (not r.multigents_passed and r.attempts_used >= 1)
    ]
    retry_recovery_rate = (
        sum(1 for r in retried if r.recovered_on_retry) / len(retried) if retried else 0.0
    )

    predicted_unrepro = [
        r for r in results if r.multigents_status == RunStatus.UNREPRODUCIBLE
    ]
    if predicted_unrepro:
        unreproducible_precision = sum(
            1 for r in predicted_unrepro if not r.expected_reproducible
        ) / len(predicted_unrepro)
    else:
        unreproducible_precision = 1.0 if control_count == 0 else 0.0

    unverified_patch_leakage = (
        sum(1 for r in results if r.unverified_leak) / total_cases if total_cases else 0.0
    )
    mean_latency_ms = (
        sum(r.latency_ms for r in results) / total_cases if total_cases else 0.0
    )
    mean_tokens = sum(r.tokens_used for r in results) / total_cases if total_cases else 0.0

    return BenchmarkSummary(
        total_cases=total_cases,
        reproducible_cases=repro_count,
        control_cases=control_count,
        baseline_pass_rate=baseline_pass_rate,
        multigents_pass_rate=multigents_pass_rate,
        retry_recovery_rate=retry_recovery_rate,
        unreproducible_precision=unreproducible_precision,
        unverified_patch_leakage=unverified_patch_leakage,
        mean_latency_ms=mean_latency_ms,
        mean_tokens=mean_tokens,
        results=results,
    )


def _render_markdown_report(summary: BenchmarkSummary) -> str:
    """Render a concise UK-English Markdown evaluation report with zero em dashes."""
    lines = [
        "# MultiGents Benchmark Evaluation Report",
        "",
        "## Summary Metrics",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Total cases | {summary.total_cases} |",
        f"| Reproducible cases | {summary.reproducible_cases} |",
        f"| Unreproducible control cases | {summary.control_cases} |",
        f"| Single-shot baseline pass rate | {summary.baseline_pass_rate:.1%} |",
        f"| MultiGents pass rate | {summary.multigents_pass_rate:.1%} |",
        f"| Retry recovery rate | {summary.retry_recovery_rate:.1%} |",
        f"| Unreproducible precision | {summary.unreproducible_precision:.1%} |",
        f"| Unverified patch leakage | {summary.unverified_patch_leakage:.1%} |",
        f"| Mean latency (ms) | {summary.mean_latency_ms:.1f} |",
        f"| Mean tokens per case | {summary.mean_tokens:.1f} |",
        "",
        "## Per-Case Results",
        "",
        (
            "| Case ID | Category | Reproducible | Baseline | MultiGents | Status | "
            "Attempts | Retry Recovered | Unverified Leak | Latency (ms) | Tokens |"
        ),
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for res in summary.results:
        lines.append(
            f"| {res.case_id} | {res.category} | {res.expected_reproducible} | "
            f"{res.baseline_passed} | {res.multigents_passed} | {res.multigents_status.value} | "
            f"{res.attempts_used} | {res.recovered_on_retry} | {res.unverified_leak} | "
            f"{res.latency_ms} | {res.tokens_used} |"
        )
    lines.append("")
    return "\n".join(lines)


async def _execute_benchmark(
    cases: list[BenchmarkCase],
    llm: LLMClient,
    sandbox: SandboxRunner,
    output_dir: Path,
    workspace_root: Path,
) -> BenchmarkSummary:
    """Run baseline and MultiGents across all cases and persist summary artefacts."""
    batch_tag = uuid4().hex[:8]
    repos_root = workspace_root / f"repos-{batch_tag}"
    runs_base = workspace_root / f"runs-{batch_tag}"
    results: list[CaseEvalResult] = []

    for case in cases:
        repo_dir = materialise_case_repo(case, repos_root / case.case_id)

        baseline_passed = await _run_single_shot_baseline(
            case=case,
            repo_dir=repo_dir,
            baseline_run_dir=runs_base / f"baseline-{case.case_id}",
            llm=llm,
            sandbox=sandbox,
        )

        run_id = f"eval-{case.case_id}-{batch_tag}"
        deps = GraphDeps(llm=llm, sandbox=sandbox, runs_root=runs_base)
        graph = build_graph(deps, checkpointer=MemorySaver())
        initial_state: PipelineState = {
            "run_id": run_id,
            "thread_id": f"thread-{run_id}",
            "config": RunConfig(
                repo_path=str(repo_dir),
                bug_report=case.bug_report,
            ),
        }

        start_time = time.monotonic()
        final_state = await graph.ainvoke(
            initial_state,
            config={"configurable": {"thread_id": f"thread-{run_id}"}},
        )
        latency_ms = int((time.monotonic() - start_time) * 1000)

        raw_status = final_state.get("status", RunStatus.ESCALATED_HUMAN)
        multigents_status = (
            raw_status if isinstance(raw_status, RunStatus) else RunStatus(raw_status)
        )
        verification_result = final_state.get("verification_result")
        verified_ok = bool(verification_result is not None and verification_result.passed)

        multigents_passed = (
            case.expected_reproducible
            and multigents_status == RunStatus.AWAITING_APPROVAL
            and verified_ok
        )
        repair_attempt = int(final_state.get("repair_attempt", 0))
        attempt_history = final_state.get("attempt_history") or []
        attempts_used = len(attempt_history)
        recovered_on_retry = multigents_passed and repair_attempt >= 1
        unverified_leak = (
            multigents_status == RunStatus.AWAITING_APPROVAL and not verified_ok
        )
        tokens_used = int(final_state.get("tokens_used", 0))

        results.append(
            CaseEvalResult(
                case_id=case.case_id,
                category=case.category,
                expected_reproducible=case.expected_reproducible,
                baseline_passed=baseline_passed,
                multigents_passed=multigents_passed,
                multigents_status=multigents_status,
                attempts_used=attempts_used,
                recovered_on_retry=recovered_on_retry,
                unverified_leak=unverified_leak,
                latency_ms=latency_ms,
                tokens_used=tokens_used,
            )
        )

    summary = _compute_summary(results)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "benchmark_results.json").write_text(
        summary.model_dump_json(indent=2),
        encoding="utf-8",
        newline="\n",
    )
    (output_dir / "benchmark_report.md").write_text(
        _render_markdown_report(summary),
        encoding="utf-8",
        newline="\n",
    )
    return summary


async def run_benchmark(
    cases: list[BenchmarkCase],
    llm: LLMClient,
    sandbox: SandboxRunner,
    output_dir: Path,
    runs_root: Path | None = None,
) -> BenchmarkSummary:
    """Run the 20-case benchmark comparing Single-Shot Baseline against MultiGents."""
    resolved_output = Path(output_dir)
    if runs_root is None:
        with tempfile.TemporaryDirectory(prefix="multigents-eval-") as tmp_dir:
            return await _execute_benchmark(
                cases=cases,
                llm=llm,
                sandbox=sandbox,
                output_dir=resolved_output,
                workspace_root=Path(tmp_dir),
            )

    resolved_runs = Path(runs_root)
    resolved_runs.mkdir(parents=True, exist_ok=True)
    return await _execute_benchmark(
        cases=cases,
        llm=llm,
        sandbox=sandbox,
        output_dir=resolved_output,
        workspace_root=resolved_runs,
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for running the benchmark harness."""
    parser = argparse.ArgumentParser(
        description="Run MultiGents benchmark evaluation against Single-Shot Baseline.",
    )
    parser.add_argument(
        "--cases",
        type=Path,
        default=Path("../benchmarks/cases"),
        help="Directory containing benchmark case JSON files.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("../data/benchmarks"),
        help="Directory where benchmark_results.json and benchmark_report.md are written.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional maximum number of cases to execute.",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Optional LLM model override (for example qwen2.5:7b).",
    )
    return parser.parse_args(argv)


def main() -> None:
    """CLI entry point for executing the MultiGents benchmark suite."""
    args = _parse_args()
    settings = get_settings()
    if args.model:
        settings = settings.model_copy(update={"llm_model": args.model})

    cases = load_corpus(args.cases)
    if args.limit is not None:
        cases = cases[: args.limit]

    llm = OllamaOpenAIClient.from_settings(settings)
    sandbox = DockerSandboxRunner()

    summary = asyncio.run(
        run_benchmark(
            cases=cases,
            llm=llm,
            sandbox=sandbox,
            output_dir=args.output,
        )
    )
    print(
        f"Benchmark complete ({summary.total_cases} cases): "
        f"baseline={summary.baseline_pass_rate:.1%}, "
        f"multigents={summary.multigents_pass_rate:.1%}, "
        f"retry_recovery={summary.retry_recovery_rate:.1%}, "
        f"unreproducible_precision={summary.unreproducible_precision:.1%}, "
        f"unverified_leakage={summary.unverified_patch_leakage:.1%}"
    )


if __name__ == "__main__":
    main()
