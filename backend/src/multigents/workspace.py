"""Isolated Git workspace management and verified patch export pipeline."""

import os
import subprocess
from pathlib import Path

from pydantic import BaseModel

from multigents.schemas import ErrorType


class WorkspaceInfo(BaseModel):
    """Metadata describing a staged isolated Git workspace."""

    workspace_path: Path
    base_commit: str


class ExportResult(BaseModel):
    """Artifacts produced by exporting a verified fix."""

    patch_path: Path
    branch_name: str | None = None


class WorkspaceError(Exception):
    """Raised when Git workspace validation, staging, reset or export fails."""

    def __init__(
        self,
        message: str,
        error_type: ErrorType = ErrorType.WORKSPACE_ERROR,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type


def _run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Execute a git subprocess in cwd and raise WorkspaceError on failure."""
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as exc:
        raise WorkspaceError(f"Failed to execute git {' '.join(args)}: {exc}") from exc

    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise WorkspaceError(f"Git command failed ({' '.join(args)}): {detail}")
    return proc


def _ensure_git_identity(workspace_path: Path) -> None:
    """Configure local git user.name and user.email in workspace if unset."""
    defaults = (
        ("user.name", "MultiGents"),
        ("user.email", "multigents@local"),
    )
    for key, fallback in defaults:
        probe = subprocess.run(
            ["git", "config", key],
            cwd=workspace_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if probe.returncode != 0 or not probe.stdout.strip():
            _run_git(workspace_path, "config", key, fallback)


def prepare_workspace(repo_path: Path, run_dir: Path) -> WorkspaceInfo:
    """Clone only the clean HEAD commit of repo_path into an isolated workspace."""
    repo_path = Path(repo_path)
    run_dir = Path(run_dir)

    if not repo_path.exists() or not repo_path.is_dir():
        raise WorkspaceError(f"Repository path does not exist or is not a directory: {repo_path}")

    toplevel = _run_git(repo_path, "rev-parse", "--show-toplevel").stdout.strip()
    if not os.path.samefile(Path(toplevel), repo_path):
        raise WorkspaceError(f"Path is not the root of a Git repository: {repo_path}")

    base_commit = _run_git(repo_path, "rev-parse", "--verify", "HEAD").stdout.strip()

    run_dir.mkdir(parents=True, exist_ok=True)
    workspace_path = run_dir / "workspace"
    if workspace_path.exists():
        raise WorkspaceError(f"Target workspace directory already exists: {workspace_path}")

    _run_git(
        run_dir,
        "clone",
        "--no-hardlinks",
        "--local",
        str(repo_path.resolve()),
        str(workspace_path),
    )

    return WorkspaceInfo(workspace_path=workspace_path, base_commit=base_commit)


def reset_workspace(workspace_path: Path, base_commit: str) -> None:
    """Reset workspace tracked files and clean untracked files back to base_commit."""
    workspace_path = Path(workspace_path)
    if not workspace_path.is_dir():
        raise WorkspaceError(f"Workspace path does not exist: {workspace_path}")

    _run_git(workspace_path, "reset", "--hard", base_commit)
    _run_git(workspace_path, "clean", "-fd")


def capture_unified_diff(workspace_path: Path) -> str:
    """Return the UTF-8 unified diff for uncommitted tracked edits in workspace_path."""
    workspace_path = Path(workspace_path)
    if not workspace_path.is_dir():
        raise WorkspaceError(f"Workspace path does not exist: {workspace_path}")

    return _run_git(workspace_path, "diff").stdout


def finalize_export(
    source_repo: Path,
    workspace_path: Path,
    run_dir: Path,
    run_id: str,
    create_branch: bool = False,
) -> ExportResult:
    """Write verified.patch and optionally fetch a local branch into source_repo."""
    source_repo = Path(source_repo)
    workspace_path = Path(workspace_path)
    run_dir = Path(run_dir)

    if not source_repo.is_dir():
        raise WorkspaceError(f"Source repository path does not exist: {source_repo}")
    if not workspace_path.is_dir():
        raise WorkspaceError(f"Workspace path does not exist: {workspace_path}")
    if not run_id or not run_id.strip():
        raise WorkspaceError("run_id must not be empty")

    diff = capture_unified_diff(workspace_path)
    run_dir.mkdir(parents=True, exist_ok=True)
    patch_path = run_dir / "verified.patch"
    patch_path.write_text(diff, encoding="utf-8", newline="\n")

    branch_name: str | None = None
    if create_branch:
        branch_name = f"multigents/{run_id}"
        _ensure_git_identity(workspace_path)
        _run_git(workspace_path, "checkout", "-B", branch_name)
        _run_git(workspace_path, "add", "-A")
        _run_git(workspace_path, "commit", "-m", f"multigents: verified fix for {run_id}")
        _run_git(
            source_repo,
            "fetch",
            str(workspace_path.resolve()),
            f"refs/heads/{branch_name}:refs/heads/{branch_name}",
        )

    return ExportResult(patch_path=patch_path, branch_name=branch_name)
