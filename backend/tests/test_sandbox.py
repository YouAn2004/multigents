"""Tests for the ephemeral offline Docker sandbox runner."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from docker.errors import DockerException

from multigents.sandbox import (
    DockerSandboxRunner,
    SandboxInfraError,
    SandboxResult,
    SandboxRunner,
    validate_pytest_command,
)
from multigents.schemas import ErrorType


def _make_mock_container(
    status_code: int = 0,
    stdout: bytes = b"ok\n",
    stderr: bytes = b"",
) -> MagicMock:
    """Create a mock Docker container with stdout/stderr log dispatch."""
    container = MagicMock()
    container.wait.return_value = {"StatusCode": status_code}

    def _logs(*, stdout: bool = True, stderr: bool = True, **_kwargs: object) -> bytes:
        if stdout and not stderr:
            return _stdout_bytes
        if stderr and not stdout:
            return _stderr_bytes
        return _stdout_bytes + _stderr_bytes

    _stdout_bytes = stdout
    _stderr_bytes = stderr
    container.logs.side_effect = _logs
    return container


@pytest.mark.parametrize(
    ("cmd", "expected"),
    [
        ("pytest -q tests/test_a.py", ["pytest", "-q", "tests/test_a.py"]),
        ("pytest", ["pytest"]),
        ("  pytest -k 'test_one or test_two'  ", ["pytest", "-k", "test_one or test_two"]),
    ],
)
def test_validate_pytest_command_allowlist_accepts_valid(
    cmd: str, expected: list[str]
) -> None:
    assert validate_pytest_command(cmd) == expected


@pytest.mark.parametrize(
    "cmd",
    [
        "bash -c pytest",
        "pytest; ls",
        "pytest && echo hi",
        "pytest $(id)",
        "",
        "   ",
        "pytest | cat",
        "pytest > out.txt",
        "pytest < in.txt",
        "pytest `id`",
        "pytest\nls",
        "python -m pytest",
    ],
)
def test_validate_pytest_command_allowlist(cmd: str) -> None:
    with pytest.raises(ValueError):
        validate_pytest_command(cmd)


def test_docker_sandbox_passes_strict_isolation_flags_and_removes_container(
    tmp_path: Path,
) -> None:
    mock_client = MagicMock()
    mock_container = _make_mock_container(
        status_code=0,
        stdout=b"1 passed in 0.05s\n",
        stderr=b"",
    )
    mock_client.containers.create.return_value = mock_container

    runner: SandboxRunner = DockerSandboxRunner(docker_client=mock_client)
    res = runner.run_pytest(
        workspace_path=tmp_path,
        test_command="pytest -q tests/test_a.py",
        read_only=True,
        timeout_sec=30,
        image="multigents-sandbox:latest",
    )

    assert isinstance(res, SandboxResult)
    assert res.exit_code == 0
    assert res.stdout == "1 passed in 0.05s\n"
    assert res.stderr == ""
    assert res.timed_out is False
    assert res.duration_ms >= 0

    mock_client.containers.create.assert_called_once()
    create_kwargs = mock_client.containers.create.call_args.kwargs
    assert create_kwargs["image"] == "multigents-sandbox:latest"
    assert create_kwargs["command"] == [
        "pytest",
        "-q",
        "tests/test_a.py",
        "-o",
        "cache_dir=/tmp/.pytest_cache",
    ]
    assert create_kwargs["working_dir"] == "/workspace"
    assert create_kwargs["detach"] is True
    assert create_kwargs["network_mode"] == "none"
    assert create_kwargs["mem_limit"] == "512m"
    assert create_kwargs["nano_cpus"] == 1_000_000_000
    assert create_kwargs["pids_limit"] == 128
    assert create_kwargs["read_only"] is True
    assert create_kwargs["tmpfs"] == {"/tmp": "size=64m"}
    assert create_kwargs["user"] == "runner"
    assert create_kwargs["volumes"] == {
        str(tmp_path.resolve()): {"bind": "/workspace", "mode": "ro"}
    }
    assert create_kwargs["environment"] == {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": "/workspace",
        "HOME": "/tmp",
        "RUFF_CACHE_DIR": "/tmp/.ruff_cache",
        "PYTEST_CACHE_DIR": "/tmp/.pytest_cache",
    }

    mock_container.start.assert_called_once_with()
    mock_container.wait.assert_called_once_with(timeout=30)
    mock_container.remove.assert_called_once_with(force=True)


def test_docker_sandbox_read_write_mount_when_read_only_false(tmp_path: Path) -> None:
    mock_client = MagicMock()
    mock_container = _make_mock_container(status_code=0)
    mock_client.containers.create.return_value = mock_container

    runner = DockerSandboxRunner(docker_client=mock_client)
    runner.run_pytest(
        workspace_path=tmp_path,
        test_command="pytest -q",
        read_only=False,
        timeout_sec=30,
        image="multigents-sandbox:latest",
    )

    create_kwargs = mock_client.containers.create.call_args.kwargs
    assert create_kwargs["read_only"] is True
    assert create_kwargs["volumes"][str(tmp_path.resolve())]["mode"] == "rw"
    mock_container.remove.assert_called_once_with(force=True)


@pytest.mark.parametrize(
    "timeout_exc",
    [
        TimeoutError("container wait timed out"),
        requests.exceptions.ReadTimeout("read timed out"),
    ],
)
def test_docker_sandbox_timeout_forces_kill_and_remove(
    tmp_path: Path,
    timeout_exc: Exception,
) -> None:
    mock_client = MagicMock()
    mock_container = _make_mock_container(
        stdout=b"partial stdout\n",
        stderr=b"partial stderr\n",
    )
    mock_container.wait.side_effect = timeout_exc
    mock_client.containers.create.return_value = mock_container

    runner = DockerSandboxRunner(docker_client=mock_client)
    res = runner.run_pytest(
        workspace_path=tmp_path,
        test_command="pytest -q",
        read_only=True,
        timeout_sec=5,
        image="multigents-sandbox:latest",
    )

    assert res.timed_out is True
    assert res.exit_code == 124
    assert "partial stdout" in res.stdout
    assert "partial stderr" in res.stderr
    mock_container.kill.assert_called_once_with()
    mock_container.remove.assert_called_once_with(force=True)


def test_docker_daemon_error_raises_sandbox_infra_error(tmp_path: Path) -> None:
    mock_client = MagicMock()
    mock_client.containers.create.side_effect = DockerException("daemon unavailable")

    runner = DockerSandboxRunner(docker_client=mock_client)
    with pytest.raises(SandboxInfraError) as exc_info:
        runner.run_pytest(
            workspace_path=tmp_path,
            test_command="pytest -q",
            read_only=True,
            timeout_sec=30,
            image="multigents-sandbox:latest",
        )

    assert exc_info.value.error_type == ErrorType.INFRA_DOCKER_UNAVAILABLE
    assert "daemon unavailable" in exc_info.value.message


def test_docker_start_error_still_removes_container(tmp_path: Path) -> None:
    mock_client = MagicMock()
    mock_container = _make_mock_container()
    mock_container.start.side_effect = DockerException("start failed")
    mock_client.containers.create.return_value = mock_container

    runner = DockerSandboxRunner(docker_client=mock_client)
    with pytest.raises(SandboxInfraError) as exc_info:
        runner.run_pytest(
            workspace_path=tmp_path,
            test_command="pytest -q",
            read_only=True,
            timeout_sec=30,
            image="multigents-sandbox:latest",
        )

    assert exc_info.value.error_type == ErrorType.INFRA_DOCKER_UNAVAILABLE
    mock_container.remove.assert_called_once_with(force=True)


@pytest.mark.parametrize(
    "bad_files",
    [
        ["../secret.py"],
        ["src/../../secret.py"],
        ["/etc/passwd"],
        ["\\Windows\\system32\\cmd.exe"],
        ["C:\\repo\\app.py"],
        [""],
        ["."],
        ["--fix"],
    ],
)
def test_run_ruff_rejects_unsafe_paths(tmp_path: Path, bad_files: list[str]) -> None:
    mock_client = MagicMock()
    runner = DockerSandboxRunner(docker_client=mock_client)

    with pytest.raises(ValueError):
        runner.run_ruff(
            workspace_path=tmp_path,
            files=bad_files,
            timeout_sec=30,
            image="multigents-sandbox:latest",
        )

    mock_client.containers.create.assert_not_called()


def test_run_ruff_validates_relative_paths_and_runs_ruff_check(tmp_path: Path) -> None:
    mock_client = MagicMock()
    mock_container = _make_mock_container(status_code=0, stdout=b"All checks passed!\n")
    mock_client.containers.create.return_value = mock_container

    runner = DockerSandboxRunner(docker_client=mock_client)
    res = runner.run_ruff(
        workspace_path=tmp_path,
        files=["src/app.py", "tests\\test_app.py"],
        timeout_sec=15,
        image="multigents-sandbox:latest",
    )

    assert res.exit_code == 0
    assert res.stdout == "All checks passed!\n"
    assert res.timed_out is False

    create_kwargs = mock_client.containers.create.call_args.kwargs
    assert create_kwargs["command"] == [
        "ruff",
        "check",
        "--ignore",
        "EXE002",
        "src/app.py",
        "tests/test_app.py",
    ]
    assert create_kwargs["volumes"] == {
        str(tmp_path.resolve()): {"bind": "/workspace", "mode": "ro"}
    }
    assert create_kwargs["read_only"] is True
    assert create_kwargs["network_mode"] == "none"
    mock_container.remove.assert_called_once_with(force=True)


def test_check_health_reports_ping_status(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_client = MagicMock()
    mock_client.ping.return_value = True
    monkeypatch.setattr("multigents.sandbox.docker.from_env", lambda: mock_client)

    runner = DockerSandboxRunner()
    assert runner.check_health() == (True, "ok")

    mock_client.ping.side_effect = DockerException("connection refused")
    ok, msg = runner.check_health()
    assert ok is False
    assert "connection refused" in msg
