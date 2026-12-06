"""Deterministic Patch Guard and atomic search-and-replace engine for MultiGents."""

import difflib
import hashlib
import re
import subprocess
from pathlib import Path, PurePosixPath, PureWindowsPath

from pydantic import BaseModel

from multigents.schemas import ErrorType, PatchProposal
from multigents.workspace import capture_unified_diff, reset_workspace

_DRIVE_PREFIX_PATTERN = re.compile(r"^[A-Za-z]:")


class PatchGuardError(Exception):
    """Raised when a patch proposal violates Patch Guard safety or matching rules."""

    def __init__(self, error_type: ErrorType, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.reason_code = reason_code
        self.message = message


class ValidatedPatch(BaseModel):
    """Result returned after a patch passes all guards and is applied atomically."""

    diff: str
    patch_hash: str
    edited_files: list[str]


def _normalise_relative_posix_path(raw_path: str, workspace_path: Path) -> str:
    """Validate and normalise a target file path to a safe relative POSIX path."""
    if not raw_path or not raw_path.strip() or "\x00" in raw_path:
        raise PatchGuardError(
            ErrorType.PATCH_GUARD_REJECTED,
            "UNSAFE_PATH",
            f"Empty or malformed file path: {raw_path!r}",
        )

    if raw_path.startswith(("/", "\\")) or _DRIVE_PREFIX_PATTERN.match(raw_path):
        raise PatchGuardError(
            ErrorType.PATCH_GUARD_REJECTED,
            "UNSAFE_PATH",
            f"Absolute paths are forbidden: {raw_path!r}",
        )

    if PureWindowsPath(raw_path).is_absolute() or PurePosixPath(raw_path).is_absolute():
        raise PatchGuardError(
            ErrorType.PATCH_GUARD_REJECTED,
            "UNSAFE_PATH",
            f"Absolute paths are forbidden: {raw_path!r}",
        )

    slash_path = raw_path.replace("\\", "/")
    raw_segments = slash_path.split("/")
    if ".." in raw_segments:
        raise PatchGuardError(
            ErrorType.PATCH_GUARD_REJECTED,
            "UNSAFE_PATH",
            f"Parent directory traversal is forbidden: {raw_path!r}",
        )

    parts = [segment for segment in raw_segments if segment not in ("", ".")]
    if not parts:
        raise PatchGuardError(
            ErrorType.PATCH_GUARD_REJECTED,
            "UNSAFE_PATH",
            f"Path does not resolve to a file inside workspace: {raw_path!r}",
        )

    if any(part.lower() == ".git" for part in parts):
        raise PatchGuardError(
            ErrorType.PATCH_GUARD_REJECTED,
            "UNSAFE_PATH",
            f"Edits inside .git directory are forbidden: {raw_path!r}",
        )

    norm_path = "/".join(parts)
    _assert_no_symlink_components(workspace_path, norm_path)

    workspace_root = Path(workspace_path).resolve()
    candidate = (workspace_root / norm_path).resolve()
    if candidate == workspace_root or not candidate.is_relative_to(workspace_root):
        raise PatchGuardError(
            ErrorType.PATCH_GUARD_REJECTED,
            "UNSAFE_PATH",
            f"Path escapes workspace root: {raw_path!r}",
        )

    return norm_path


def _assert_no_symlink_components(workspace_path: Path, norm_path: str) -> None:
    """Reject paths where any component on disk is a symbolic link."""
    current = Path(workspace_path)
    for part in norm_path.split("/"):
        current = current / part
        if current.is_symlink():
            raise PatchGuardError(
                ErrorType.PATCH_GUARD_REJECTED,
                "UNSAFE_PATH",
                f"Symlink path component is forbidden: {norm_path!r}",
            )


def _normalise_allowed_files(allowed_files: list[str], workspace_path: Path) -> set[str]:
    """Normalise valid relative paths from the planner allow-list."""
    normalised: set[str] = set()
    for entry in allowed_files:
        try:
            normalised.add(_normalise_relative_posix_path(entry, workspace_path))
        except PatchGuardError:
            continue
    return normalised


def _is_test_path(norm_path: str) -> bool:
    """Return True if norm_path targets a test directory or test file."""
    parts = norm_path.split("/")
    basename = parts[-1].lower()
    in_tests_dir = any(part.lower() == "tests" for part in parts[:-1])
    return in_tests_dir or basename.startswith("test_") or basename.endswith("_test.py")


def _normalise_newlines(text: str) -> str:
    """Convert CRLF and CR line endings to LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _assert_git_regular_file(workspace_path: Path, base_commit: str, norm_path: str) -> None:
    """Ensure norm_path is a regular file (100644 or 100755) at base_commit."""
    proc = subprocess.run(
        ["git", "ls-tree", base_commit, "--", norm_path],
        cwd=workspace_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise PatchGuardError(
            ErrorType.PATCH_GUARD_REJECTED,
            "PATCH_NOT_FOUND",
            f"Unable to inspect target at base commit: {norm_path}",
        )

    ls_out = proc.stdout.strip()
    if not ls_out:
        # Check ancestor prefixes in case an intermediate directory is a committed symlink.
        parts = norm_path.split("/")
        for idx in range(1, len(parts)):
            prefix = "/".join(parts[:idx])
            anc_proc = subprocess.run(
                ["git", "ls-tree", base_commit, "--", prefix],
                cwd=workspace_path,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            anc_out = anc_proc.stdout.strip()
            if anc_out:
                anc_mode = anc_out.splitlines()[0].split()[0]
                if anc_mode != "040000":
                    raise PatchGuardError(
                        ErrorType.PATCH_GUARD_REJECTED,
                        "UNSAFE_PATH",
                        f"Non-directory path component at base commit ({anc_mode}): {prefix}",
                    )
        raise PatchGuardError(
            ErrorType.PATCH_GUARD_REJECTED,
            "PATCH_NOT_FOUND",
            f"Target file does not exist at base commit: {norm_path}",
        )

    mode = ls_out.splitlines()[0].split()[0]
    if mode not in ("100644", "100755"):
        raise PatchGuardError(
            ErrorType.PATCH_GUARD_REJECTED,
            "UNSAFE_PATH",
            f"Target path is not a regular file at base commit (mode {mode}): {norm_path}",
        )


def _has_crlf_git_attr(workspace_path: Path, norm_path: str) -> bool:
    """Return True if gitattributes explicitly configures eol=crlf for norm_path."""
    proc = subprocess.run(
        ["git", "check-attr", "-z", "eol", "--", norm_path],
        cwd=workspace_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        return False
    fields = proc.stdout.split("\0")
    return len(fields) >= 3 and fields[2] == "crlf"


def _read_base_file(
    workspace_path: Path,
    base_commit: str,
    norm_path: str,
) -> tuple[str, str]:
    """Read target file at base_commit without modifying disk; return (lf_text, line_ending)."""
    _assert_git_regular_file(workspace_path, base_commit, norm_path)

    proc = subprocess.run(
        ["git", "cat-file", "-p", f"{base_commit}:{norm_path}"],
        cwd=workspace_path,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise PatchGuardError(
            ErrorType.PATCH_GUARD_REJECTED,
            "PATCH_NOT_FOUND",
            f"Target file does not exist at base commit: {norm_path}",
        )

    blob_bytes = proc.stdout
    has_crlf = b"\r\n" in blob_bytes or _has_crlf_git_attr(workspace_path, norm_path)
    line_ending = "\r\n" if has_crlf else "\n"

    try:
        raw_text = blob_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PatchGuardError(
            ErrorType.PATCH_GUARD_REJECTED,
            "UNSAFE_PATH",
            f"Target file is not valid UTF-8 text: {norm_path}",
        ) from exc

    return _normalise_newlines(raw_text), line_ending


def _compute_canonical_diff(
    original_texts: dict[str, str],
    working_texts: dict[str, str],
) -> str:
    """Compute a deterministic LF-normalised unified diff across sorted modified files."""
    chunks: list[str] = []
    for path in sorted(working_texts.keys()):
        diff_lines = difflib.unified_diff(
            original_texts[path].splitlines(keepends=True),
            working_texts[path].splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            lineterm="\n",
        )
        chunks.extend(diff_lines)
    return "".join(chunks)


def validate_and_apply_patch(
    workspace_path: Path,
    base_commit: str,
    proposal: PatchProposal,
    allowed_files: list[str],
    allow_test_edits: bool,
    attempted_patch_hashes: list[str],
) -> ValidatedPatch:
    """Validate a PatchProposal in memory and apply it atomically to workspace_path."""
    workspace_path = Path(workspace_path)

    if not proposal.edits:
        raise PatchGuardError(
            ErrorType.PATCH_GUARD_REJECTED,
            "EMPTY_PROPOSAL",
            "Patch proposal must contain at least one edit.",
        )

    allowed_set = _normalise_allowed_files(allowed_files, workspace_path)
    normalised_edits: list[tuple[str, str, str]] = []

    for edit in proposal.edits:
        norm_path = _normalise_relative_posix_path(edit.file_path, workspace_path)
        if not allow_test_edits and _is_test_path(norm_path):
            raise PatchGuardError(
                ErrorType.PATCH_GUARD_REJECTED,
                "TEST_EDIT_FORBIDDEN",
                f"Editing test path is forbidden when allow_test_edits is False: {norm_path}",
            )
        if norm_path not in allowed_set:
            raise PatchGuardError(
                ErrorType.PATCH_GUARD_REJECTED,
                "OUT_OF_SCOPE",
                f"File is outside planner allowed_files scope: {norm_path}",
            )
        normalised_edits.append((norm_path, edit.search_block, edit.replace_block))

    original_texts: dict[str, str] = {}
    working_texts: dict[str, str] = {}
    line_endings: dict[str, str] = {}

    for norm_path, search_block, replace_block in normalised_edits:
        if norm_path not in working_texts:
            lf_text, line_ending = _read_base_file(workspace_path, base_commit, norm_path)
            original_texts[norm_path] = lf_text
            working_texts[norm_path] = lf_text
            line_endings[norm_path] = line_ending

        norm_search = _normalise_newlines(search_block)
        norm_replace = _normalise_newlines(replace_block)

        if not norm_search:
            raise PatchGuardError(
                ErrorType.PATCH_GUARD_REJECTED,
                "PATCH_NOT_FOUND",
                f"Empty search_block is not permitted for {norm_path}",
            )

        occurrences = working_texts[norm_path].count(norm_search)
        if occurrences == 0:
            raise PatchGuardError(
                ErrorType.PATCH_GUARD_REJECTED,
                "PATCH_NOT_FOUND",
                f"search_block not found in {norm_path}",
            )
        if occurrences > 1:
            raise PatchGuardError(
                ErrorType.PATCH_GUARD_REJECTED,
                "PATCH_AMBIGUOUS",
                f"search_block matched {occurrences} locations in {norm_path}; must be unique",
            )

        working_texts[norm_path] = working_texts[norm_path].replace(norm_search, norm_replace, 1)

    canonical_diff = _compute_canonical_diff(original_texts, working_texts)
    patch_hash = hashlib.sha256(canonical_diff.encode("utf-8")).hexdigest()

    if patch_hash in attempted_patch_hashes:
        raise PatchGuardError(
            ErrorType.DUPLICATE_PATCH_LOOP,
            "DUPLICATE_PATCH_LOOP",
            f"Duplicate patch detected (hash {patch_hash[:12]})",
        )

    # Atomic apply: only touch disk after every validation check succeeds.
    reset_workspace(workspace_path, base_commit)

    edited_files = sorted(working_texts.keys())
    for norm_path in edited_files:
        _assert_no_symlink_components(workspace_path, norm_path)
        output_text = working_texts[norm_path]
        if line_endings[norm_path] == "\r\n":
            output_text = output_text.replace("\n", "\r\n")
        (workspace_path / norm_path).write_bytes(output_text.encode("utf-8"))

    diff = capture_unified_diff(workspace_path)
    return ValidatedPatch(
        diff=diff,
        patch_hash=patch_hash,
        edited_files=edited_files,
    )
