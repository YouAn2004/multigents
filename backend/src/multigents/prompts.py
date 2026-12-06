"""Context-budgeted prompt builders and deterministic file/log slicers."""

from pathlib import Path

from multigents.schemas import FixPlan, TriageReport

TRUNCATION_MARKER = "\n... [TRUNCATED] ...\n"
MAX_COMBINED_PROMPT_CHARS = 28000
MAX_REPAIR_PROMPT_CHARS = 24000


def _head_tail_truncate(text: str, max_chars: int) -> str:
    """Deterministically keep head and tail within max_chars using a [TRUNCATED] marker."""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= len(TRUNCATION_MARKER):
        return TRUNCATION_MARKER[:max_chars]

    budget = max_chars - len(TRUNCATION_MARKER)
    head_len = budget // 2
    tail_len = budget - head_len
    tail = text[-tail_len:] if tail_len > 0 else ""
    return f"{text[:head_len]}{TRUNCATION_MARKER}{tail}"


def slice_file_with_lines(path: Path, max_chars: int = 8000) -> str:
    """Read a UTF-8 file, prefix 1-based line numbers and head-and-tail truncate if oversized."""
    content = path.read_text(encoding="utf-8", errors="replace")
    numbered = "\n".join(
        f"{idx}: {line}" for idx, line in enumerate(content.splitlines(), start=1)
    )
    return _head_tail_truncate(numbered, max_chars)


def truncate_log(text: str, max_chars: int = 4000) -> str:
    """Deterministically head-and-tail truncate oversized command or test logs."""
    return _head_tail_truncate(text, max_chars)


def _format_snippets(snippets: dict[str, str], total_budget: int) -> str:
    """Format file snippets within a shared character budget."""
    if not snippets:
        return "(none)"

    per_file_overhead = 40
    per_file_budget = max(
        200,
        (total_budget - len(snippets) * per_file_overhead) // len(snippets),
    )
    sections = [
        f"### File: {file_path}\n{_head_tail_truncate(content, per_file_budget)}"
        for file_path, content in snippets.items()
    ]
    return _head_tail_truncate("\n\n".join(sections), total_budget)


def _format_file_tree(file_tree: list[str], max_chars: int = 3000) -> str:
    """Format repository file paths within max_chars."""
    if not file_tree:
        return "(empty)"
    return _head_tail_truncate("\n".join(file_tree), max_chars)


def _enforce_prompt_budget(
    system_prompt: str,
    user_prompt: str,
    max_combined_chars: int = MAX_COMBINED_PROMPT_CHARS,
) -> tuple[str, str]:
    """Guarantee system_prompt + user_prompt never exceeds max_combined_chars."""
    remaining = max(0, max_combined_chars - len(system_prompt))
    return system_prompt, _head_tail_truncate(user_prompt, remaining)


def build_triage_prompt(
    bug_report: str,
    file_tree: list[str],
    failing_output: str,
    file_snippets: dict[str, str],
) -> tuple[str, str]:
    """Build budgeted system and user prompts for the triage agent."""
    system_prompt = (
        "You are a software triage specialist. Analyse the bug report, repository tree, "
        "failing test output and file snippets.\n"
        "Respond with ONLY a valid JSON object matching this schema:\n"
        '{\n'
        '  "failing_tests": ["list of failing test identifiers"],\n'
        '  "implicated_files": ["list of relative file paths"],\n'
        '  "symptom_summary": "concise summary of observed failure symptoms"\n'
        '}'
    )
    user_prompt = (
        f"## Bug Report\n{_head_tail_truncate(bug_report, 2000)}\n\n"
        f"## Repository File Tree\n{_format_file_tree(file_tree, 3000)}\n\n"
        f"## Failing Test Output\n{truncate_log(failing_output, 4000)}\n\n"
        f"## File Snippets\n{_format_snippets(file_snippets, 14000)}\n\n"
        "Return ONLY the JSON object with keys: failing_tests, implicated_files, symptom_summary."
    )
    return _enforce_prompt_budget(system_prompt, user_prompt)


def build_planner_prompt(
    bug_report: str,
    triage: TriageReport,
    file_snippets: dict[str, str],
) -> tuple[str, str]:
    """Build budgeted system and user prompts for the repair planner agent."""
    system_prompt = (
        "You are a repair planner. Identify the root cause and minimal set of source files "
        "that should be modified to fix the defect.\n"
        "Respond with ONLY a valid JSON object matching this schema:\n"
        "{\n"
        '  "root_cause": "concise root cause explanation",\n'
        '  "allowed_files": ["list of relative file paths to modify"],\n'
        '  "strategy": "minimal step-by-step repair strategy",\n'
        '  "risk_level": "low | medium | high"\n'
        "}"
    )
    triage_json = _head_tail_truncate(triage.model_dump_json(indent=2), 3000)
    user_prompt = (
        f"## Bug Report\n{_head_tail_truncate(bug_report, 2000)}\n\n"
        f"## Triage Report\n{triage_json}\n\n"
        f"## Implicated File Snippets\n{_format_snippets(file_snippets, 16000)}\n\n"
        "Return ONLY the JSON object with keys: root_cause, allowed_files, strategy, risk_level."
    )
    return _enforce_prompt_budget(system_prompt, user_prompt)


def build_coder_prompt(
    plan: FixPlan,
    allowed_file_contents: dict[str, str],
    feedback: str | None,
) -> tuple[str, str]:
    """Build budgeted system and user prompts for the search-and-replace coder agent."""
    system_prompt = (
        "You are a precision code repair agent. Produce minimal search-and-replace edits "
        "restricted strictly to the allowed files.\n"
        "Each search_block must match exact existing text in the target file.\n"
        "Respond with ONLY a valid JSON object matching this schema:\n"
        "{\n"
        '  "summary": "short description of the patch",\n'
        '  "edits": [\n'
        "    {\n"
        '      "file_path": "relative path from allowed_files",\n'
        '      "search_block": "exact existing lines to replace",\n'
        '      "replace_block": "replacement lines",\n'
        '      "rationale": "why this edit fixes the issue"\n'
        "    }\n"
        "  ]\n"
        "}"
    )
    plan_json = _head_tail_truncate(plan.model_dump_json(indent=2), 3000)
    feedback_section = (
        f"## Verification / Operator Feedback\n{_head_tail_truncate(feedback, 3000)}\n\n"
        if feedback
        else ""
    )
    files_section = _format_snippets(allowed_file_contents, 16000)
    user_prompt = (
        f"## Fix Plan\n{plan_json}\n\n"
        f"{feedback_section}"
        f"## Allowed File Contents\n{files_section}\n\n"
        "Return ONLY the JSON object with keys: summary, edits "
        "(each edit having file_path, search_block, replace_block, rationale)."
    )
    return _enforce_prompt_budget(system_prompt, user_prompt)


def build_schema_repair_prompt(
    original_user_prompt: str,
    raw_output: str,
    validation_error: str,
) -> str:
    """Build a bounded repair prompt asking the LLM to fix invalid JSON or schema output."""
    err_section = _head_tail_truncate(validation_error, 2000)
    raw_section = _head_tail_truncate(raw_output, 6000)
    orig_section = _head_tail_truncate(original_user_prompt, 14000)
    prompt = (
        "Your previous response did not match the required JSON schema.\n\n"
        f"## Validation Error\n{err_section}\n\n"
        f"## Previous Raw Output\n{raw_section}\n\n"
        f"## Original Task\n{orig_section}\n\n"
        "Respond with ONLY a valid JSON object matching the required schema, "
        "without markdown prose or commentary."
    )
    return _head_tail_truncate(prompt, MAX_REPAIR_PROMPT_CHARS)
