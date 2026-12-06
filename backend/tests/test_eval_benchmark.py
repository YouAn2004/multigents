"""Tests for the 20-case benchmark corpus, materialisation and evaluation harness."""

import json
import subprocess
import sys
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from multigents.eval.benchmark import BenchmarkSummary, run_benchmark
from multigents.eval.corpus import BenchmarkCase, load_corpus, materialise_case_repo
from multigents.llm import LLMResponse
from multigents.sandbox import SandboxResult
from multigents.schemas import (
    FixPlan,
    PatchProposal,
    RunStatus,
    SearchReplaceEdit,
    TriageReport,
)

T = TypeVar("T", bound=BaseModel)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CASES_DIR = _REPO_ROOT / "benchmarks" / "cases"


def _run_pytest_local(repo_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def test_corpus_has_20_cases_with_18_failing_bugs_and_2_unreproducible_controls(
    tmp_path: Path,
) -> None:
    """Verify all 20 benchmark cases load, reproducible bugs fail then pass, controls pass."""
    cases = load_corpus(_CASES_DIR)
    assert len(cases) == 20

    reproducible = [case for case in cases if case.expected_reproducible]
    controls = [case for case in cases if not case.expected_reproducible]
    assert len(reproducible) == 18
    assert len(controls) == 2

    for case in reproducible:
        assert case.reference_patch, f"{case.case_id} must define a reference_patch"
        repo_dir = materialise_case_repo(case, tmp_path / case.case_id)
        assert (repo_dir / ".git").is_dir()

        baseline = _run_pytest_local(repo_dir)
        assert baseline.returncode != 0, (
            f"Expected baseline pytest failure for {case.case_id}, got exit 0:\n"
            f"{baseline.stdout}\n{baseline.stderr}"
        )

        for rel_path, fixed_content in case.reference_patch.items():
            assert not rel_path.startswith("tests/"), (
                f"{case.case_id} reference_patch must not modify test files: {rel_path}"
            )
            target = repo_dir / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(fixed_content, encoding="utf-8", newline="\n")

        fixed = _run_pytest_local(repo_dir)
        assert fixed.returncode == 0, (
            f"Expected pytest pass after reference_patch for {case.case_id}:\n"
            f"{fixed.stdout}\n{fixed.stderr}"
        )

    for case in controls:
        assert case.reference_patch is None, f"{case.case_id} control must have null patch"
        repo_dir = materialise_case_repo(case, tmp_path / case.case_id)
        baseline = _run_pytest_local(repo_dir)
        assert baseline.returncode == 0, (
            f"Expected control {case.case_id} to pass baseline pytest:\n"
            f"{baseline.stdout}\n{baseline.stderr}"
        )


class _DeterministicEvalLLM:
    """Deterministic LLM double scripted for 4-case benchmark runner verification."""

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        node_name: str,
    ) -> LLMResponse[T]:
        del system_prompt
        if "src/pagination.py" in user_prompt or "paginate(" in user_prompt:
            case_key = "case_01"
        elif "src/search.py" in user_prompt or "binary_search(" in user_prompt:
            case_key = "case_02"
        elif "src/window.py" in user_prompt or "moving_average(" in user_prompt:
            case_key = "case_03"
        else:
            case_key = "unknown"

        parsed: BaseModel
        if node_name == "triage_agent":
            file_map = {
                "case_01": (
                    "tests/test_pagination.py::test_first_and_second_pages",
                    "src/pagination.py",
                ),
                "case_02": (
                    "tests/test_search.py::test_binary_search_bounds",
                    "src/search.py",
                ),
                "case_03": (
                    "tests/test_window.py::test_moving_average_includes_final_window",
                    "src/window.py",
                ),
            }
            test_id, src_file = file_map[case_key]
            parsed = TriageReport(
                failing_tests=[test_id],
                implicated_files=[src_file],
                symptom_summary=f"Failure in {src_file}",
            )
        elif node_name == "planner_agent":
            src_map = {
                "case_01": "src/pagination.py",
                "case_02": "src/search.py",
                "case_03": "src/window.py",
            }
            src_file = src_map[case_key]
            parsed = FixPlan(
                root_cause=f"Defect in {src_file}",
                allowed_files=[src_file],
                strategy=f"Fix boundary condition in {src_file}",
                risk_level="low",
            )
        elif node_name in ("coder_agent", "baseline_single_shot"):
            if case_key == "case_01":
                parsed = PatchProposal(
                    summary="Fix 1-based page start index",
                    edits=[
                        SearchReplaceEdit(
                            file_path="src/pagination.py",
                            search_block="    start = page * page_size",
                            replace_block="    start = (page - 1) * page_size",
                            rationale="Convert 1-based page number to 0-based index",
                        )
                    ],
                )
            elif case_key == "case_02":
                is_retry = (
                    node_name == "coder_agent"
                    and "Verification / Operator Feedback" in user_prompt
                )
                if not is_retry:
                    # Baseline and first MultiGents attempt emit a flawed edit.
                    parsed = PatchProposal(
                        summary="Flawed attempt leaving strict inequality",
                        edits=[
                            SearchReplaceEdit(
                                file_path="src/search.py",
                                search_block="    while low < high:",
                                replace_block="    while low < high + 0:",
                                rationale="No-op boundary attempt",
                            )
                        ],
                    )
                else:
                    parsed = PatchProposal(
                        summary="Use inclusive loop condition in binary_search",
                        edits=[
                            SearchReplaceEdit(
                                file_path="src/search.py",
                                search_block="    while low < high:",
                                replace_block="    while low <= high:",
                                rationale="Include equality case when low == high",
                            )
                        ],
                    )
            elif case_key == "case_03":
                parsed = PatchProposal(
                    summary="Include final sliding window",
                    edits=[
                        SearchReplaceEdit(
                            file_path="src/window.py",
                            search_block="    for idx in range(len(values) - window):",
                            replace_block="    for idx in range(len(values) - window + 1):",
                            rationale="Iterate through the last valid starting index",
                        )
                    ],
                )
            else:
                parsed = PatchProposal(summary="No-op", edits=[])
        else:
            raise AssertionError(f"Unexpected node_name {node_name!r}")

        assert isinstance(parsed, response_model)
        return LLMResponse(
            parsed=parsed,
            raw_text=parsed.model_dump_json(),
            prompt_tokens=60,
            completion_tokens=40,
            total_tokens=100,
        )

    async def check_health(self) -> tuple[bool, str]:
        return True, "ok (deterministic)"


class _LocalPytestSandbox:
    """Fake sandbox running real local pytest inside the isolated workspace."""

    def run_pytest(
        self,
        workspace_path: Path,
        test_command: str,
        read_only: bool = True,
        timeout_sec: int = 30,
        image: str = "multigents-sandbox:latest",
    ) -> SandboxResult:
        del test_command, read_only, timeout_sec, image
        proc = _run_pytest_local(workspace_path)
        return SandboxResult(
            exit_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
            duration_ms=15,
            timed_out=False,
        )

    def run_ruff(
        self,
        workspace_path: Path,
        files: list[str],
        timeout_sec: int = 30,
        image: str = "multigents-sandbox:latest",
    ) -> SandboxResult:
        del workspace_path, files, timeout_sec, image
        return SandboxResult(
            exit_code=0,
            stdout="All checks passed!\n",
            stderr="",
            duration_ms=5,
            timed_out=False,
        )

    def check_health(self) -> tuple[bool, str]:
        return True, "ok (local)"


async def test_benchmark_runner_computes_metrics_and_writes_json_and_markdown(
    tmp_path: Path,
) -> None:
    """Verify run_benchmark executes baseline + MultiGents, tracks retries and writes reports."""
    all_cases = {case.case_id: case for case in load_corpus(_CASES_DIR)}
    selected: list[BenchmarkCase] = [
        all_cases["case_01"],
        all_cases["case_02"],
        all_cases["case_03"],
        all_cases["case_19"],
    ]

    output_dir = tmp_path / "bench_out"
    runs_root = tmp_path / "bench_runs"

    summary = await run_benchmark(
        cases=selected,
        llm=_DeterministicEvalLLM(),
        sandbox=_LocalPytestSandbox(),
        output_dir=output_dir,
        runs_root=runs_root,
    )

    assert isinstance(summary, BenchmarkSummary)
    assert summary.total_cases == 4
    assert summary.reproducible_cases == 3
    assert summary.control_cases == 1
    assert summary.unverified_patch_leakage == 0.0
    assert summary.unreproducible_precision == 1.0
    assert summary.retry_recovery_rate > 0.0
    assert summary.multigents_pass_rate == 1.0
    assert summary.baseline_pass_rate < summary.multigents_pass_rate

    by_id = {result.case_id: result for result in summary.results}
    assert by_id["case_02"].baseline_passed is False
    assert by_id["case_02"].multigents_passed is True
    assert by_id["case_02"].recovered_on_retry is True
    assert by_id["case_19"].multigents_status == RunStatus.UNREPRODUCIBLE

    results_json = output_dir / "benchmark_results.json"
    report_md = output_dir / "benchmark_report.md"
    assert results_json.is_file()
    assert report_md.is_file()

    payload = json.loads(results_json.read_text(encoding="utf-8"))
    assert payload["total_cases"] == 4
    assert payload["unverified_patch_leakage"] == 0.0
    assert len(payload["results"]) == 4

    report_text = report_md.read_text(encoding="utf-8")
    assert "case_01" in report_text
    assert "case_19" in report_text
    assert "\u2014" not in report_text
