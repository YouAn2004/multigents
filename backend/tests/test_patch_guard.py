"""Tests for deterministic Patch Guard validation and atomic search-and-replace."""

import subprocess
from pathlib import Path

import pytest

from multigents.patch_guard import PatchGuardError, ValidatedPatch, validate_and_apply_patch
from multigents.schemas import ErrorType, PatchProposal, SearchReplaceEdit
from multigents.workspace import prepare_workspace


def _run_git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout.strip()


def _make_proposal(
    file_path: str,
    search_block: str,
    replace_block: str,
    rationale: str = "fix bug",
) -> PatchProposal:
    return PatchProposal(
        summary="Test patch proposal",
        edits=[
            SearchReplaceEdit(
                file_path=file_path,
                search_block=search_block,
                replace_block=replace_block,
                rationale=rationale,
            )
        ],
    )


def test_rejects_path_traversal_and_git_dir(
    make_sample_git_repo: Path, tmp_path: Path
) -> None:
    info = prepare_workspace(repo_path=make_sample_git_repo, run_dir=tmp_path / "run1")
    unsafe_paths = [
        "../escape.py",
        "..\\escape.py",
        "/etc/passwd",
        "C:/escape.py",
        ".git/config",
        "sub/../.git/hooks/pre-commit",
        "",
    ]

    for bad_path in unsafe_paths:
        proposal = _make_proposal(
            file_path=bad_path,
            search_block="anything",
            replace_block="replaced",
        )
        with pytest.raises(PatchGuardError) as exc_info:
            validate_and_apply_patch(
                workspace_path=info.workspace_path,
                base_commit=info.base_commit,
                proposal=proposal,
                allowed_files=["app.py", bad_path],
                allow_test_edits=False,
                attempted_patch_hashes=[],
            )
        assert exc_info.value.error_type == ErrorType.PATCH_GUARD_REJECTED
        assert exc_info.value.reason_code == "UNSAFE_PATH"


def test_rejects_out_of_scope_and_tests_edit_unless_operator_enabled(
    make_sample_git_repo: Path, tmp_path: Path
) -> None:
    repo = make_sample_git_repo
    (repo / "extra.py").write_text("VALUE = 1\n", encoding="utf-8", newline="\n")
    (repo / "test_root.py").write_text(
        "def test_one():\n    assert True\n", encoding="utf-8", newline="\n"
    )
    (repo / "helper_test.py").write_text(
        "def test_two():\n    assert True\n", encoding="utf-8", newline="\n"
    )
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "add extra and root test files")

    info = prepare_workspace(repo_path=repo, run_dir=tmp_path / "run2")

    # Even when tests/test_app.py is explicitly in allowed_files, allow_test_edits=False blocks it.
    for test_path in ("tests/test_app.py", "test_root.py", "helper_test.py"):
        proposal = _make_proposal(
            file_path=test_path,
            search_block="assert",
            replace_block="assert not",
        )
        with pytest.raises(PatchGuardError) as exc_info:
            validate_and_apply_patch(
                workspace_path=info.workspace_path,
                base_commit=info.base_commit,
                proposal=proposal,
                allowed_files=[test_path],
                allow_test_edits=False,
                attempted_patch_hashes=[],
            )
        assert exc_info.value.error_type == ErrorType.PATCH_GUARD_REJECTED
        assert exc_info.value.reason_code == "TEST_EDIT_FORBIDDEN"

    # Out-of-scope non-test file must raise OUT_OF_SCOPE.
    out_of_scope_proposal = _make_proposal(
        file_path="extra.py",
        search_block="VALUE = 1",
        replace_block="VALUE = 2",
    )
    with pytest.raises(PatchGuardError) as exc_info:
        validate_and_apply_patch(
            workspace_path=info.workspace_path,
            base_commit=info.base_commit,
            proposal=out_of_scope_proposal,
            allowed_files=["app.py"],
            allow_test_edits=False,
            attempted_patch_hashes=[],
        )
    assert exc_info.value.error_type == ErrorType.PATCH_GUARD_REJECTED
    assert exc_info.value.reason_code == "OUT_OF_SCOPE"

    # When operator enables allow_test_edits=True and test file is in allowed_files, edit succeeds.
    allowed_test_proposal = _make_proposal(
        file_path="tests/test_app.py",
        search_block="assert add(1, 2) == 3",
        replace_block="assert add(1, 2) == -1",
    )
    result = validate_and_apply_patch(
        workspace_path=info.workspace_path,
        base_commit=info.base_commit,
        proposal=allowed_test_proposal,
        allowed_files=["tests/test_app.py"],
        allow_test_edits=True,
        attempted_patch_hashes=[],
    )
    assert isinstance(result, ValidatedPatch)
    assert result.edited_files == ["tests/test_app.py"]
    assert "assert add(1, 2) == -1" in (info.workspace_path / "tests" / "test_app.py").read_text(
        encoding="utf-8"
    )


def test_rejects_not_found_ambiguous_and_duplicate_hash(
    make_sample_git_repo: Path, tmp_path: Path
) -> None:
    repo = make_sample_git_repo
    (repo / "dup.py").write_text(
        "def f():\n    return 1\n\ndef g():\n    return 1\n",
        encoding="utf-8",
        newline="\n",
    )
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "add duplicate lines")

    info = prepare_workspace(repo_path=repo, run_dir=tmp_path / "run3")

    # Empty edits list -> EMPTY_PROPOSAL.
    with pytest.raises(PatchGuardError) as empty_exc:
        validate_and_apply_patch(
            workspace_path=info.workspace_path,
            base_commit=info.base_commit,
            proposal=PatchProposal(summary="empty", edits=[]),
            allowed_files=["app.py"],
            allow_test_edits=False,
            attempted_patch_hashes=[],
        )
    assert empty_exc.value.error_type == ErrorType.PATCH_GUARD_REJECTED
    assert empty_exc.value.reason_code == "EMPTY_PROPOSAL"

    # Missing search block -> PATCH_NOT_FOUND.
    with pytest.raises(PatchGuardError) as missing_exc:
        validate_and_apply_patch(
            workspace_path=info.workspace_path,
            base_commit=info.base_commit,
            proposal=_make_proposal("app.py", "return a * b", "return a + b"),
            allowed_files=["app.py"],
            allow_test_edits=False,
            attempted_patch_hashes=[],
        )
    assert missing_exc.value.error_type == ErrorType.PATCH_GUARD_REJECTED
    assert missing_exc.value.reason_code == "PATCH_NOT_FOUND"

    # Ambiguous search block (appears twice) -> PATCH_AMBIGUOUS.
    with pytest.raises(PatchGuardError) as ambiguous_exc:
        validate_and_apply_patch(
            workspace_path=info.workspace_path,
            base_commit=info.base_commit,
            proposal=_make_proposal("dup.py", "    return 1", "    return 2"),
            allowed_files=["dup.py"],
            allow_test_edits=False,
            attempted_patch_hashes=[],
        )
    assert ambiguous_exc.value.error_type == ErrorType.PATCH_GUARD_REJECTED
    assert ambiguous_exc.value.reason_code == "PATCH_AMBIGUOUS"

    # Apply a valid patch once to capture its patch_hash, then replay with attempted_patch_hashes.
    valid_proposal = _make_proposal("app.py", "    return a - b", "    return a + b")
    first_result = validate_and_apply_patch(
        workspace_path=info.workspace_path,
        base_commit=info.base_commit,
        proposal=valid_proposal,
        allowed_files=["app.py"],
        allow_test_edits=False,
        attempted_patch_hashes=[],
    )
    assert len(first_result.patch_hash) == 64

    # Verify duplicate patch detection works against base_commit without modifying disk.
    (info.workspace_path / "app.py").write_text(
        "def add(a, b):\n    return a - b\n",
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(PatchGuardError) as dup_exc:
        validate_and_apply_patch(
            workspace_path=info.workspace_path,
            base_commit=info.base_commit,
            proposal=valid_proposal,
            allowed_files=["app.py"],
            allow_test_edits=False,
            attempted_patch_hashes=[first_result.patch_hash],
        )
    assert dup_exc.value.error_type == ErrorType.DUPLICATE_PATCH_LOOP
    assert dup_exc.value.reason_code == "DUPLICATE_PATCH_LOOP"
    assert (info.workspace_path / "app.py").read_text(encoding="utf-8") == (
        "def add(a, b):\n    return a - b\n"
    )


def test_atomic_failure_leaves_workspace_untouched(
    make_sample_git_repo: Path, tmp_path: Path
) -> None:
    info = prepare_workspace(repo_path=make_sample_git_repo, run_dir=tmp_path / "run4")
    original_bytes = (info.workspace_path / "app.py").read_bytes()

    proposal = PatchProposal(
        summary="Two edits where the second fails",
        edits=[
            SearchReplaceEdit(
                file_path="app.py",
                search_block="    return a - b",
                replace_block="    return a + b",
                rationale="first valid edit",
            ),
            SearchReplaceEdit(
                file_path="app.py",
                search_block="def nonexistent():\n    pass",
                replace_block="def nonexistent():\n    return 0",
                rationale="second missing edit",
            ),
        ],
    )

    with pytest.raises(PatchGuardError) as exc_info:
        validate_and_apply_patch(
            workspace_path=info.workspace_path,
            base_commit=info.base_commit,
            proposal=proposal,
            allowed_files=["app.py"],
            allow_test_edits=False,
            attempted_patch_hashes=[],
        )

    assert exc_info.value.error_type == ErrorType.PATCH_GUARD_REJECTED
    assert exc_info.value.reason_code == "PATCH_NOT_FOUND"
    assert (info.workspace_path / "app.py").read_bytes() == original_bytes


def test_crlf_file_matches_lf_search_block_and_preserves_crlf(tmp_path: Path) -> None:
    repo = tmp_path / "crlf_repo"
    repo.mkdir(parents=True, exist_ok=True)
    _run_git(repo, "init", "-b", "main")
    _run_git(repo, "config", "user.name", "Test User")
    _run_git(repo, "config", "user.email", "test@example.com")
    _run_git(repo, "config", "core.autocrlf", "false")

    crlf_file = repo / "win_mod.py"
    crlf_file.write_bytes(b"def greet(name):\r\n    return 'bye ' + name\r\n")

    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "commit crlf file")

    info = prepare_workspace(repo_path=repo, run_dir=tmp_path / "run5")
    _run_git(info.workspace_path, "config", "core.autocrlf", "false")

    # Confirm staged workspace file genuinely starts with CRLF on disk.
    assert (info.workspace_path / "win_mod.py").read_bytes() == (
        b"def greet(name):\r\n    return 'bye ' + name\r\n"
    )

    # Ollama/LLM emits LF search_block and replace_block.
    proposal = _make_proposal(
        file_path="win_mod.py",
        search_block="def greet(name):\n    return 'bye ' + name",
        replace_block="def greet(name):\n    return 'hi ' + name",
    )

    result = validate_and_apply_patch(
        workspace_path=info.workspace_path,
        base_commit=info.base_commit,
        proposal=proposal,
        allowed_files=["win_mod.py"],
        allow_test_edits=False,
        attempted_patch_hashes=[],
    )

    assert isinstance(result, ValidatedPatch)
    assert result.edited_files == ["win_mod.py"]
    updated_bytes = (info.workspace_path / "win_mod.py").read_bytes()
    assert updated_bytes == b"def greet(name):\r\n    return 'hi ' + name\r\n"
    assert b"\r\n" in updated_bytes
    assert "+    return 'hi ' + name" in result.diff


def test_sequential_edits_to_same_file_and_dirty_workspace_baseline(
    make_sample_git_repo: Path, tmp_path: Path
) -> None:
    repo = make_sample_git_repo
    (repo / "app.py").write_text(
        "def add(a, b):\n    return a - b\n\ndef sub(a, b):\n    return a + b\n",
        encoding="utf-8",
        newline="\n",
    )
    _run_git(repo, "add", "app.py")
    _run_git(repo, "commit", "-m", "add sub function")

    info = prepare_workspace(repo_path=repo, run_dir=tmp_path / "run6")

    # Simulate dirty modification from a previous failed attempt on disk.
    (info.workspace_path / "app.py").write_text(
        "def broken():\n    pass\n",
        encoding="utf-8",
        newline="\n",
    )

    proposal = PatchProposal(
        summary="Fix both add and sub sequentially against base_commit",
        edits=[
            SearchReplaceEdit(
                file_path="./app.py",
                search_block="    return a - b",
                replace_block="    return a + b",
                rationale="fix add",
            ),
            SearchReplaceEdit(
                file_path="app.py",
                search_block="def sub(a, b):\n    return a + b",
                replace_block="def sub(a, b):\n    return a - b",
                rationale="fix sub",
            ),
        ],
    )

    result = validate_and_apply_patch(
        workspace_path=info.workspace_path,
        base_commit=info.base_commit,
        proposal=proposal,
        allowed_files=["app.py"],
        allow_test_edits=False,
        attempted_patch_hashes=[],
    )

    assert result.edited_files == ["app.py"]
    assert (info.workspace_path / "app.py").read_text(encoding="utf-8") == (
        "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n"
    )


def test_rejects_committed_symlink_to_git_or_tests(
    make_sample_git_repo: Path, tmp_path: Path
) -> None:
    repo = make_sample_git_repo

    # Commit two 120000 symlinks directly into the git index so the test is independent
    # of Windows SeCreateSymbolicLinkPrivilege while exercising real git tree mode 120000.
    for link_name, target in (
        ("link_to_git", ".git/config"),
        ("link_to_test", "tests/test_app.py"),
    ):
        oid_proc = subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=repo,
            input=target,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        oid = oid_proc.stdout.strip()
        _run_git(repo, "update-index", "--add", "--cacheinfo", f"120000,{oid},{link_name}")

    _run_git(repo, "commit", "-m", "commit internal symlinks")
    info = prepare_workspace(repo_path=repo, run_dir=tmp_path / "run_symlink")

    git_config_before = (info.workspace_path / ".git" / "config").read_bytes()
    test_app_before = (info.workspace_path / "tests" / "test_app.py").read_bytes()

    for link_name, search_text in (
        ("link_to_git", ".git/config"),
        ("link_to_test", "tests/test_app.py"),
    ):
        proposal = _make_proposal(
            file_path=link_name,
            search_block=search_text,
            replace_block="tampered",
        )
        with pytest.raises(PatchGuardError) as exc_info:
            validate_and_apply_patch(
                workspace_path=info.workspace_path,
                base_commit=info.base_commit,
                proposal=proposal,
                allowed_files=[link_name],
                allow_test_edits=False,
                attempted_patch_hashes=[],
            )
        assert exc_info.value.error_type == ErrorType.PATCH_GUARD_REJECTED
        assert exc_info.value.reason_code == "UNSAFE_PATH"

    assert (info.workspace_path / ".git" / "config").read_bytes() == git_config_before
    assert (info.workspace_path / "tests" / "test_app.py").read_bytes() == test_app_before


def test_dirty_crlf_on_disk_does_not_flip_lf_base_commit_to_crlf(tmp_path: Path) -> None:
    repo = tmp_path / "lf_repo"
    repo.mkdir(parents=True, exist_ok=True)
    _run_git(repo, "init", "-b", "main")
    _run_git(repo, "config", "user.name", "Test User")
    _run_git(repo, "config", "user.email", "test@example.com")
    _run_git(repo, "config", "core.autocrlf", "false")

    (repo / "app.py").write_bytes(b"def add(a, b):\n    return a - b\n")
    _run_git(repo, "add", "app.py")
    _run_git(repo, "commit", "-m", "commit lf file")

    info = prepare_workspace(repo_path=repo, run_dir=tmp_path / "run_dirty_crlf")
    _run_git(info.workspace_path, "config", "core.autocrlf", "false")

    # Simulate dirty CRLF bytes left on disk from an earlier failed attempt.
    (info.workspace_path / "app.py").write_bytes(b"def add(a, b):\r\n    return a - b\r\n")

    proposal = _make_proposal(
        file_path="app.py",
        search_block="    return a - b",
        replace_block="    return a + b",
    )
    result = validate_and_apply_patch(
        workspace_path=info.workspace_path,
        base_commit=info.base_commit,
        proposal=proposal,
        allowed_files=["app.py"],
        allow_test_edits=False,
        attempted_patch_hashes=[],
    )

    assert result.edited_files == ["app.py"]
    updated_bytes = (info.workspace_path / "app.py").read_bytes()
    assert updated_bytes == b"def add(a, b):\n    return a + b\n"
    assert b"\r\n" not in updated_bytes


