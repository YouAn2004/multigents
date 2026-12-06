"""Shared pytest fixtures for MultiGents tests."""

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

import pytest
from pydantic import BaseModel

from multigents.llm import LLMResponse
from multigents.sandbox import SandboxResult
from multigents.schemas import (
    FixPlan,
    PatchProposal,
    SearchReplaceEdit,
    TriageReport,
)

T = TypeVar("T", bound=BaseModel)


def _run_git(cwd: Path, *args: str) -> str:
    """Execute a git command inside cwd and return stripped stdout."""
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout.strip()


class FakeLLMClient:
    """Scriptable fake LLMClient for deterministic unit and graph tests."""

    def __init__(
        self,
        responses: dict[str, list[Any]] | None = None,
        default_tokens: int = 100,
        healthy: bool = True,
    ) -> None:
        self.responses: dict[str, list[Any]] = {
            key: list(values) for key, values in (responses or {}).items()
        }
        self.default_tokens = default_tokens
        self.healthy = healthy
        self.calls: list[dict[str, Any]] = []

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        node_name: str,
    ) -> LLMResponse[T]:
        """Return next scripted structured response or raise scripted error."""
        self.calls.append(
            {
                "node_name": node_name,
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "response_model": response_model,
            }
        )
        queue = self.responses.get(node_name)
        if not queue:
            raise AssertionError(f"No scripted FakeLLMClient response for node {node_name!r}")

        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if callable(item) and not isinstance(item, (BaseModel, BaseException)):
            item = item(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_model=response_model,
                node_name=node_name,
            )

        if isinstance(item, BaseException):
            raise item
        if isinstance(item, type) and issubclass(item, BaseException):
            raise item("scripted LLM error")
        if isinstance(item, LLMResponse):
            return item
        if isinstance(item, BaseModel):
            prompt_tokens = self.default_tokens // 2
            completion_tokens = self.default_tokens - prompt_tokens
            return LLMResponse(
                parsed=item,  # type: ignore[arg-type]
                raw_text=item.model_dump_json(),
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=self.default_tokens,
            )
        raise TypeError(f"Unsupported scripted FakeLLMClient item: {type(item)!r}")

    async def check_health(self) -> tuple[bool, str]:
        """Return configured fake health status."""
        if self.healthy:
            return True, "ok (fake)"
        return False, "unreachable (fake)"


class FakeSandboxRunner:
    """Scriptable fake SandboxRunner for deterministic unit and graph tests."""

    def __init__(
        self,
        pytest_results: list[Any] | None = None,
        ruff_results: list[Any] | None = None,
        pytest_fn: Callable[[Path, str, bool, int, str], SandboxResult] | None = None,
        ruff_fn: Callable[[Path, list[str], int, str], SandboxResult] | None = None,
        healthy: bool = True,
    ) -> None:
        self.pytest_results: list[Any] = list(pytest_results or [])
        self.ruff_results: list[Any] = list(ruff_results or [])
        self.pytest_fn = pytest_fn
        self.ruff_fn = ruff_fn
        self.healthy = healthy
        self.pytest_calls: list[dict[str, Any]] = []
        self.ruff_calls: list[dict[str, Any]] = []

    def run_pytest(
        self,
        workspace_path: Path,
        test_command: str,
        read_only: bool = True,
        timeout_sec: int = 30,
        image: str = "multigents-sandbox:latest",
    ) -> SandboxResult:
        """Execute scripted or callback pytest check."""
        self.pytest_calls.append(
            {
                "workspace_path": Path(workspace_path),
                "test_command": test_command,
                "read_only": read_only,
                "timeout_sec": timeout_sec,
                "image": image,
            }
        )
        if self.pytest_results:
            item = (
                self.pytest_results.pop(0)
                if len(self.pytest_results) > 1
                else self.pytest_results[0]
            )
            if callable(item) and not isinstance(item, (SandboxResult, BaseException)):
                item = item(Path(workspace_path), test_command, read_only, timeout_sec, image)
            if isinstance(item, BaseException):
                raise item
            return item
        if self.pytest_fn is not None:
            return self.pytest_fn(Path(workspace_path), test_command, read_only, timeout_sec, image)
        return SandboxResult(exit_code=0, stdout="1 passed\n", stderr="", duration_ms=10)

    def run_ruff(
        self,
        workspace_path: Path,
        files: list[str],
        timeout_sec: int = 30,
        image: str = "multigents-sandbox:latest",
    ) -> SandboxResult:
        """Execute scripted or callback ruff check."""
        self.ruff_calls.append(
            {
                "workspace_path": Path(workspace_path),
                "files": list(files),
                "timeout_sec": timeout_sec,
                "image": image,
            }
        )
        if self.ruff_results:
            item = (
                self.ruff_results.pop(0)
                if len(self.ruff_results) > 1
                else self.ruff_results[0]
            )
            if callable(item) and not isinstance(item, (SandboxResult, BaseException)):
                item = item(Path(workspace_path), files, timeout_sec, image)
            if isinstance(item, BaseException):
                raise item
            return item
        if self.ruff_fn is not None:
            return self.ruff_fn(Path(workspace_path), files, timeout_sec, image)
        return SandboxResult(
            exit_code=0,
            stdout="All checks passed!\n",
            stderr="",
            duration_ms=5,
        )

    def check_health(self) -> tuple[bool, str]:
        """Return configured fake Docker health status."""
        if self.healthy:
            return True, "ok (fake)"
        return False, "unavailable (fake)"


@pytest.fixture
def fake_llm_happy() -> FakeLLMClient:
    """Provide a FakeLLMClient scripted to diagnose and fix sample_repo."""
    return FakeLLMClient(
        responses={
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
    )


@pytest.fixture
def fake_sandbox_fix_passes() -> FakeSandboxRunner:
    """Provide a FakeSandboxRunner that fails on buggy app.py and passes when fixed."""

    def _eval_pytest(
        workspace_path: Path,
        _test_command: str,
        _read_only: bool,
        _timeout_sec: int,
        _image: str,
    ) -> SandboxResult:
        app_text = (workspace_path / "app.py").read_text(encoding="utf-8")
        if "return a + b" in app_text:
            return SandboxResult(
                exit_code=0,
                stdout="1 passed in 0.04s\n",
                stderr="",
                duration_ms=20,
            )
        return SandboxResult(
            exit_code=1,
            stdout="FAILED tests/test_app.py::test_add - assert -1 == 3\n",
            stderr="",
            duration_ms=20,
        )

    return FakeSandboxRunner(pytest_fn=_eval_pytest)


@pytest.fixture
def make_sample_git_repo(tmp_path: Path) -> Path:
    """Create a clean temporary Git repository on main with a sample bug."""
    repo = tmp_path / "sample_repo"
    repo.mkdir(parents=True, exist_ok=True)

    _run_git(repo, "init", "-b", "main")
    _run_git(repo, "config", "user.name", "Test User")
    _run_git(repo, "config", "user.email", "test@example.com")

    (repo / "app.py").write_text(
        "def add(a, b):\n    return a - b\n",
        encoding="utf-8",
        newline="\n",
    )

    tests_dir = repo / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    (tests_dir / "test_app.py").write_text(
        "from app import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
        newline="\n",
    )

    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "initial commit")
    return repo
