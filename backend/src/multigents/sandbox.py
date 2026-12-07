"""Ephemeral offline Docker sandbox runner for MultiGents verification."""

import re
import shlex
import time
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Protocol

import docker
import requests
from docker.errors import DockerException
from pydantic import BaseModel

from multigents.schemas import ErrorType

_FORBIDDEN_SHELL_CHARS = (";", "&", "|", "`", "$", ">", "<", "\n", "\r")
_DRIVE_PREFIX_PATTERN = re.compile(r"^[A-Za-z]:")
_SANDBOX_ENV = {
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONPATH": "/workspace",
    "HOME": "/tmp",
    "RUFF_CACHE_DIR": "/tmp/.ruff_cache",
    "PYTEST_CACHE_DIR": "/tmp/.pytest_cache",
}


class SandboxResult(BaseModel):
    """Structured output returned from a sandboxed command execution."""

    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False


class SandboxInfraError(Exception):
    """Raised when Docker daemon or container lifecycle operations fail."""

    def __init__(
        self,
        message: str,
        error_type: ErrorType = ErrorType.INFRA_DOCKER_UNAVAILABLE,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message


class SandboxRunner(Protocol):
    """Protocol for isolated pytest and ruff execution backends."""

    def run_pytest(
        self,
        workspace_path: Path,
        test_command: str,
        read_only: bool,
        timeout_sec: int,
        image: str,
    ) -> SandboxResult:
        """Execute an allowlisted pytest command against workspace_path."""
        ...

    def run_ruff(
        self,
        workspace_path: Path,
        files: list[str],
        timeout_sec: int,
        image: str,
    ) -> SandboxResult:
        """Execute ruff check on validated relative files inside workspace_path."""
        ...

    def check_health(self) -> tuple[bool, str]:
        """Check whether the sandbox backend is reachable and healthy."""
        ...


def validate_pytest_command(cmd: str) -> list[str]:
    """Validate and tokenise a pytest command without shell metacharacters."""
    if not isinstance(cmd, str) or not cmd.strip():
        raise ValueError("test_command must be a non-empty string")

    if any(char in cmd for char in _FORBIDDEN_SHELL_CHARS):
        raise ValueError("test_command contains forbidden shell metacharacters")

    tokens = shlex.split(cmd)
    if not tokens or tokens[0] != "pytest":
        raise ValueError("test_command must start with 'pytest'")

    return tokens


def _normalise_relative_file_path(raw_path: str, workspace_root: Path) -> str:
    """Validate that raw_path is a safe relative path inside workspace_root."""
    if not raw_path or not raw_path.strip() or "\x00" in raw_path:
        raise ValueError(f"Empty or malformed file path: {raw_path!r}")

    if raw_path.lstrip().startswith("-"):
        raise ValueError(f"File path must not start with '-': {raw_path!r}")

    if raw_path.startswith(("/", "\\")) or _DRIVE_PREFIX_PATTERN.match(raw_path):
        raise ValueError(f"Absolute paths are forbidden: {raw_path!r}")

    if PureWindowsPath(raw_path).is_absolute() or PurePosixPath(raw_path).is_absolute():
        raise ValueError(f"Absolute paths are forbidden: {raw_path!r}")

    slash_path = raw_path.replace("\\", "/")
    raw_segments = slash_path.split("/")
    if ".." in raw_segments:
        raise ValueError(f"Parent directory traversal is forbidden: {raw_path!r}")

    parts = [segment for segment in raw_segments if segment not in ("", ".")]
    if not parts:
        raise ValueError(f"Path does not resolve to a file inside workspace: {raw_path!r}")

    rel_posix = "/".join(parts)
    resolved_target = (workspace_root / rel_posix).resolve()
    if not resolved_target.is_relative_to(workspace_root):
        raise ValueError(f"Path escapes workspace root: {raw_path!r}")

    return rel_posix


def _decode_logs(raw_logs: bytes | str) -> str:
    """Decode container log output into UTF-8 text."""
    if isinstance(raw_logs, bytes):
        return raw_logs.decode("utf-8", errors="replace")
    return str(raw_logs)


def _read_container_logs(container: Any, *, suppress_errors: bool) -> tuple[str, str]:
    """Read stdout and stderr logs from a Docker container."""
    try:
        stdout = _decode_logs(container.logs(stdout=True, stderr=False))
        stderr = _decode_logs(container.logs(stdout=False, stderr=True))
        return stdout, stderr
    except DockerException:
        if suppress_errors:
            return "", ""
        raise


class DockerSandboxRunner:
    """Runs pytest and ruff inside ephemeral, network-isolated Docker containers."""

    def __init__(self, docker_client: Any | None = None) -> None:
        self._client = docker_client

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = docker.from_env()
        return self._client

    def _run_container(
        self,
        *,
        workspace_path: Path,
        command: list[str],
        read_only: bool,
        timeout_sec: int,
        image: str,
    ) -> SandboxResult:
        workspace_root = Path(workspace_path).resolve()
        if not workspace_root.is_dir():
            raise ValueError(f"Workspace path does not exist: {workspace_path}")

        mount_mode = "ro" if read_only else "rw"
        start_time = time.monotonic()
        container: Any | None = None

        try:
            client = self._get_client()
            container = client.containers.create(
                image=image,
                command=command,
                working_dir="/workspace",
                detach=True,
                network_mode="none",
                mem_limit="512m",
                nano_cpus=1_000_000_000,
                pids_limit=128,
                read_only=True,
                tmpfs={"/tmp": "size=64m"},
                user="runner",
                volumes={str(workspace_root): {"bind": "/workspace", "mode": mount_mode}},
                environment=dict(_SANDBOX_ENV),
            )
            container.start()

            timed_out = False
            try:
                wait_result = container.wait(timeout=timeout_sec)
                exit_code = int(wait_result.get("StatusCode", 1))
            except (TimeoutError, requests.exceptions.Timeout):
                timed_out = True
                exit_code = 124
                try:
                    container.kill()
                except DockerException:
                    pass

            stdout, stderr = _read_container_logs(container, suppress_errors=timed_out)
            duration_ms = int((time.monotonic() - start_time) * 1000)
            return SandboxResult(
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                duration_ms=duration_ms,
                timed_out=timed_out,
            )
        except DockerException as exc:
            raise SandboxInfraError(f"Docker sandbox execution failed: {exc}") from exc
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except DockerException:
                    pass

    def run_pytest(
        self,
        workspace_path: Path,
        test_command: str,
        read_only: bool = True,
        timeout_sec: int = 30,
        image: str = "multigents-sandbox:latest",
    ) -> SandboxResult:
        """Validate test_command and run pytest inside an isolated container."""
        command = [*validate_pytest_command(test_command), "-o", "cache_dir=/tmp/.pytest_cache"]
        return self._run_container(
            workspace_path=workspace_path,
            command=command,
            read_only=read_only,
            timeout_sec=timeout_sec,
            image=image,
        )

    def run_ruff(
        self,
        workspace_path: Path,
        files: list[str],
        timeout_sec: int = 30,
        image: str = "multigents-sandbox:latest",
    ) -> SandboxResult:
        """Validate relative file paths and run ruff check inside a read-only container."""
        workspace_root = Path(workspace_path).resolve()
        safe_files = [_normalise_relative_file_path(path, workspace_root) for path in files]
        command = ["ruff", "check", "--ignore", "EXE002", *safe_files]
        return self._run_container(
            workspace_path=workspace_root,
            command=command,
            read_only=True,
            timeout_sec=timeout_sec,
            image=image,
        )

    def check_health(self) -> tuple[bool, str]:
        """Ping the Docker daemon and return health status and detail message."""
        try:
            client = self._get_client()
            client.ping()
            return True, "ok"
        except Exception as exc:
            return False, str(exc)
