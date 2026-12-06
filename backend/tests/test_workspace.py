"""Tests for isolated Git workspace staging, reset and patch export."""

import subprocess
from pathlib import Path

import pytest

from multigents.workspace import (
    ExportResult,
    WorkspaceError,
    WorkspaceInfo,
    capture_unified_diff,
    finalize_export,
    prepare_workspace,
    reset_workspace,
)


def _git_stdout(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout.strip()


def test_prepare_workspace_isolates_head_from_dirty_source_repo(
    make_sample_git_repo: Path, tmp_path: Path
) -> None:
    repo = make_sample_git_repo
    expected_head = _git_stdout(repo, "rev-parse", "HEAD")

    # Add uncommitted working tree modification and an untracked .venv directory.
    dirty_content = "def add(a, b):\n    return a - b  # dirty uncommitted edit\n"
    (repo / "app.py").write_text(dirty_content, encoding="utf-8", newline="\n")
    venv_dir = repo / ".venv"
    venv_dir.mkdir()
    (venv_dir / "junk.txt").write_text("do not copy\n", encoding="utf-8", newline="\n")

    run_dir = tmp_path / "runs" / "run1"
    info = prepare_workspace(repo_path=repo, run_dir=run_dir)

    assert isinstance(info, WorkspaceInfo)
    assert info.workspace_path == run_dir / "workspace"
    assert info.base_commit == expected_head
    assert (info.workspace_path / "app.py").read_text(encoding="utf-8") == (
        "def add(a, b):\n    return a - b\n"
    )
    assert not (info.workspace_path / ".venv").exists()
    assert (repo / "app.py").read_text(encoding="utf-8") == dirty_content
    assert (repo / ".venv" / "junk.txt").exists()


def test_prepare_workspace_rejects_missing_or_non_git_path(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "run_invalid"

    missing_path = tmp_path / "does_not_exist"
    with pytest.raises(WorkspaceError):
        prepare_workspace(repo_path=missing_path, run_dir=run_dir)

    non_git_dir = tmp_path / "plain_dir"
    non_git_dir.mkdir()
    (non_git_dir / "file.txt").write_text("hello\n", encoding="utf-8")
    with pytest.raises(WorkspaceError):
        prepare_workspace(repo_path=non_git_dir, run_dir=run_dir)


def test_reset_workspace_restores_base_commit(
    make_sample_git_repo: Path, tmp_path: Path
) -> None:
    repo = make_sample_git_repo
    run_dir = tmp_path / "runs" / "run2"
    info = prepare_workspace(repo_path=repo, run_dir=run_dir)

    (info.workspace_path / "app.py").write_text(
        "def add(a, b):\n    return a * b\n",
        encoding="utf-8",
        newline="\n",
    )
    (info.workspace_path / "stray.txt").write_text("stray\n", encoding="utf-8")

    assert capture_unified_diff(info.workspace_path) != ""

    reset_workspace(workspace_path=info.workspace_path, base_commit=info.base_commit)

    assert capture_unified_diff(info.workspace_path) == ""
    assert not (info.workspace_path / "stray.txt").exists()
    assert (info.workspace_path / "app.py").read_text(encoding="utf-8") == (
        "def add(a, b):\n    return a - b\n"
    )


def test_finalize_export_writes_patch_and_creates_branch_without_touching_main(
    make_sample_git_repo: Path, tmp_path: Path
) -> None:
    repo = make_sample_git_repo
    head_before = _git_stdout(repo, "rev-parse", "HEAD")
    main_before = _git_stdout(repo, "rev-parse", "refs/heads/main")
    current_branch_before = _git_stdout(repo, "branch", "--show-current")

    run_dir = tmp_path / "runs" / "run3"
    info = prepare_workspace(repo_path=repo, run_dir=run_dir)

    (info.workspace_path / "app.py").write_text(
        "def add(a, b):\n    return a + b\n",
        encoding="utf-8",
        newline="\n",
    )

    res = finalize_export(
        source_repo=repo,
        workspace_path=info.workspace_path,
        run_dir=run_dir,
        run_id="run3",
        create_branch=True,
    )

    assert isinstance(res, ExportResult)
    assert res.patch_path == run_dir / "verified.patch"
    assert res.patch_path.exists()
    patch_text = res.patch_path.read_text(encoding="utf-8")
    assert "+    return a + b" in patch_text
    assert res.branch_name == "multigents/run3"

    # Source repository HEAD, main branch and working tree must remain untouched.
    assert _git_stdout(repo, "rev-parse", "HEAD") == head_before
    assert _git_stdout(repo, "rev-parse", "refs/heads/main") == main_before
    assert _git_stdout(repo, "branch", "--show-current") == current_branch_before
    assert (repo / "app.py").read_text(encoding="utf-8") == (
        "def add(a, b):\n    return a - b\n"
    )

    # Branch multigents/run3 exists in source repo and contains the fix.
    branch_commit = _git_stdout(repo, "rev-parse", "--verify", "refs/heads/multigents/run3")
    assert branch_commit != head_before
    exported_app = _git_stdout(repo, "show", "refs/heads/multigents/run3:app.py")
    assert "return a + b" in exported_app


def test_finalize_export_without_branch_writes_only_patch(
    make_sample_git_repo: Path, tmp_path: Path
) -> None:
    repo = make_sample_git_repo
    run_dir = tmp_path / "runs" / "run4"
    info = prepare_workspace(repo_path=repo, run_dir=run_dir)

    (info.workspace_path / "app.py").write_text(
        "def add(a, b):\n    return a + b\n",
        encoding="utf-8",
        newline="\n",
    )

    res = finalize_export(
        source_repo=repo,
        workspace_path=info.workspace_path,
        run_dir=run_dir,
        run_id="run4",
        create_branch=False,
    )

    assert res.patch_path == run_dir / "verified.patch"
    assert res.patch_path.exists()
    assert res.branch_name is None
    assert "+    return a + b" in res.patch_path.read_text(encoding="utf-8")
    branches = _git_stdout(repo, "branch", "--list", "multigents/run4")
    assert branches == ""
