"""Benchmark corpus schema, JSON loader and clean Git repository materialiser."""

import subprocess
from pathlib import Path

from pydantic import BaseModel


class BenchmarkCase(BaseModel):
    """Single self-contained Python benchmark case for pipeline evaluation."""

    case_id: str
    category: str
    title: str
    bug_report: str
    expected_reproducible: bool
    files: dict[str, str]
    reference_patch: dict[str, str] | None = None


def _run_git(cwd: Path, *args: str) -> None:
    """Execute a git command in cwd and raise RuntimeError if it fails."""
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise RuntimeError(f"Git command failed ({' '.join(args)}): {detail}")


def load_corpus(cases_dir: Path) -> list[BenchmarkCase]:
    """Load and validate all sorted *.json benchmark cases from cases_dir."""
    directory = Path(cases_dir)
    if not directory.is_dir():
        raise FileNotFoundError(f"Benchmark cases directory does not exist: {directory}")

    cases: list[BenchmarkCase] = []
    for json_path in sorted(directory.glob("*.json")):
        raw_text = json_path.read_text(encoding="utf-8")
        cases.append(BenchmarkCase.model_validate_json(raw_text))
    return cases


def materialise_case_repo(case: BenchmarkCase, dest: Path) -> Path:
    """Write case.files into dest and create an initial local Git commit."""
    target_dir = Path(dest)
    target_dir.mkdir(parents=True, exist_ok=True)
    resolved_root = target_dir.resolve()

    for rel_path, content in case.files.items():
        if Path(rel_path).is_absolute() or ".." in rel_path.replace("\\", "/").split("/"):
            raise ValueError(f"Unsafe benchmark file path in {case.case_id}: {rel_path!r}")
        file_path = (resolved_root / rel_path).resolve()
        if not file_path.is_relative_to(resolved_root):
            raise ValueError(f"Benchmark file escapes destination in {case.case_id}: {rel_path!r}")
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content, encoding="utf-8", newline="\n")

    _run_git(resolved_root, "init")
    _run_git(resolved_root, "config", "user.name", "MultiGents")
    _run_git(resolved_root, "config", "user.email", "multigents@local")
    _run_git(resolved_root, "add", ".")
    _run_git(resolved_root, "commit", "-m", "init")
    return target_dir
