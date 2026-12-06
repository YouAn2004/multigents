"""Shared pytest fixtures for MultiGents tests."""

import subprocess
from pathlib import Path

import pytest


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
