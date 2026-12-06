"""Tests for the Ollama/OpenAI LLM client and context-budgeted prompt builders."""

import json
from pathlib import Path

import httpx
import pytest

from multigents.config import Settings
from multigents.llm import (
    LLMInfraError,
    LLMSchemaError,
    OllamaOpenAIClient,
)
from multigents.prompts import (
    build_coder_prompt,
    build_planner_prompt,
    build_schema_repair_prompt,
    build_triage_prompt,
    slice_file_with_lines,
    truncate_log,
)
from multigents.schemas import ErrorType, FixPlan, TriageReport


async def test_client_parses_fenced_json_and_tracks_tokens() -> None:
    """Verify markdown JSON fences are stripped and token usage is recorded."""
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        content = (
            "```json\n"
            '{"failing_tests": ["tests/test_app.py::test_add"], '
            '"implicated_files": ["app.py"], '
            '"symptom_summary": "add returns difference instead of sum"}\n'
            "```"
        )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {
                    "prompt_tokens": 120,
                    "completion_tokens": 45,
                    "total_tokens": 165,
                },
            },
        )

    client = OllamaOpenAIClient(
        base_url="http://localhost:11434/v1/",
        model="qwen2.5:7b",
        api_key="test-key",
        transport=httpx.MockTransport(handler),
    )

    resp = await client.generate_structured(
        system_prompt="Return JSON.",
        user_prompt="Diagnose failure.",
        response_model=TriageReport,
        node_name="triage",
    )

    assert captured["url"] == "http://localhost:11434/v1/chat/completions"
    assert captured["auth"] == "Bearer test-key"
    req_body = captured["body"]
    assert isinstance(req_body, dict)
    assert req_body["response_format"] == {"type": "json_object"}
    assert req_body["temperature"] == 0.0
    assert req_body["model"] == "qwen2.5:7b"

    assert isinstance(resp.parsed, TriageReport)
    assert resp.parsed.failing_tests == ["tests/test_app.py::test_add"]
    assert resp.parsed.implicated_files == ["app.py"]
    assert resp.prompt_tokens == 120
    assert resp.completion_tokens == 45
    assert resp.total_tokens == 165
    assert "```json" in resp.raw_text

    plain_fence_client = OllamaOpenAIClient(
        base_url="http://localhost:11434/v1",
        model="qwen2.5:7b",
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    "```\n"
                                    '{"failing_tests": ["t"], '
                                    '"implicated_files": ["a.py"], '
                                    '"symptom_summary": "s"}\n'
                                    "```"
                                )
                            }
                        }
                    ]
                },
            )
        ),
    )
    plain_resp = await plain_fence_client.generate_structured("sys", "usr", TriageReport, "triage")
    assert plain_resp.parsed.implicated_files == ["a.py"]


async def test_client_estimates_tokens_when_usage_omitted() -> None:
    """Verify token estimates fall back to len // 4 when usage is absent."""

    def handler(request: httpx.Request) -> httpx.Response:
        content = (
            '{"failing_tests": ["test_x"], '
            '"implicated_files": ["x.py"], '
            '"symptom_summary": "broken"}'
        )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": content}}]},
        )

    client = OllamaOpenAIClient(
        base_url="http://localhost:11434/v1",
        model="qwen2.5:7b",
        transport=httpx.MockTransport(handler),
    )

    sys_p = "System prompt text"
    usr_p = "User prompt text with enough chars"
    resp = await client.generate_structured(
        system_prompt=sys_p,
        user_prompt=usr_p,
        response_model=TriageReport,
        node_name="triage",
    )

    assert resp.prompt_tokens >= 1
    assert resp.completion_tokens >= 1
    assert resp.total_tokens == resp.prompt_tokens + resp.completion_tokens


async def test_client_classifies_schema_and_infra_errors() -> None:
    """Verify schema and infra errors map to LLMSchemaError and LLMInfraError."""
    bad_json_client = OllamaOpenAIClient(
        base_url="http://localhost:11434/v1",
        model="qwen2.5:7b",
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                json={"choices": [{"message": {"content": "not valid json"}}]},
            )
        ),
    )
    with pytest.raises(LLMSchemaError) as schema_exc_info:
        await bad_json_client.generate_structured("sys", "usr", TriageReport, "triage")
    assert schema_exc_info.value.error_type == ErrorType.SCHEMA_VIOLATION
    assert schema_exc_info.value.raw_text == "not valid json"
    assert schema_exc_info.value.validation_error

    missing_fields_client = OllamaOpenAIClient(
        base_url="http://localhost:11434/v1",
        model="qwen2.5:7b",
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"failing_tests": []}'}}]},
            )
        ),
    )
    with pytest.raises(LLMSchemaError) as missing_exc_info:
        await missing_fields_client.generate_structured("sys", "usr", TriageReport, "triage")
    assert missing_exc_info.value.error_type == ErrorType.SCHEMA_VIOLATION
    assert missing_exc_info.value.raw_text == '{"failing_tests": []}'

    for status_code in (429, 503):
        http_err_client = OllamaOpenAIClient(
            base_url="http://localhost:11434/v1",
            model="qwen2.5:7b",
            transport=httpx.MockTransport(
                lambda _req, code=status_code: httpx.Response(code, text="unavailable")
            ),
        )
        with pytest.raises(LLMInfraError) as infra_exc_info:
            await http_err_client.generate_structured("sys", "usr", TriageReport, "triage")
        assert infra_exc_info.value.error_type == ErrorType.INFRA_LLM_UNAVAILABLE

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    timeout_client = OllamaOpenAIClient(
        base_url="http://localhost:11434/v1",
        model="qwen2.5:7b",
        transport=httpx.MockTransport(timeout_handler),
    )
    with pytest.raises(LLMInfraError) as timeout_exc_info:
        await timeout_client.generate_structured("sys", "usr", TriageReport, "triage")
    assert timeout_exc_info.value.error_type == ErrorType.INFRA_LLM_UNAVAILABLE


async def test_client_check_health() -> None:
    """Verify check_health checks /models and returns boolean reachability status."""
    ok_client = OllamaOpenAIClient(
        base_url="http://localhost:11434/v1",
        model="qwen2.5:7b",
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"data": [{"id": "qwen2.5:7b"}]})
            if str(req.url).endswith("/models")
            else httpx.Response(404)
        ),
    )
    ok, msg = await ok_client.check_health()
    assert ok is True
    assert msg == "ok (qwen2.5:7b)"

    def fail_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    down_client = OllamaOpenAIClient(
        base_url="http://localhost:11434/v1",
        model="qwen2.5:7b",
        transport=httpx.MockTransport(fail_handler),
    )
    ok_down, msg_down = await down_client.check_health()
    assert ok_down is False
    assert msg_down

    default_client = OllamaOpenAIClient.from_settings(Settings())
    assert default_client.base_url == "http://localhost:11434/v1"
    custom_client = OllamaOpenAIClient.from_settings(
        Settings(llm_base_url="https://api.example.com/v1/")
    )
    assert custom_client.base_url == "https://api.example.com/v1"


def test_truncate_log_and_slice_file_respect_8k_token_budget(tmp_path: Path) -> None:
    """Verify oversized files and logs use head-and-tail truncation and stay under 8k tokens."""
    big_file = tmp_path / "big_module.py"
    lines = [f"value_{i} = {i}  # padding content for budget testing" for i in range(1, 2001)]
    big_file.write_text("\n".join(lines), encoding="utf-8")

    sliced = slice_file_with_lines(big_file, max_chars=8000)
    assert len(sliced) <= 8000
    assert "1: " in sliced
    assert "[TRUNCATED]" in sliced
    assert "2000: " in sliced

    bad_utf8_file = tmp_path / "binary_ish.py"
    bad_utf8_file.write_bytes(b"x = '\xff\xfe'\n")
    sliced_bad = slice_file_with_lines(bad_utf8_file, max_chars=8000)
    assert sliced_bad.startswith("1: ")

    huge_log = "LOG_HEAD_START\n" + ("FAIL line\n" * 6000) + "LOG_TAIL_END\n"
    truncated = truncate_log(huge_log, max_chars=4000)
    assert len(truncated) <= 4000
    assert "LOG_HEAD_START" in truncated
    assert "[TRUNCATED]" in truncated
    assert "LOG_TAIL_END" in truncated

    file_tree = [f"src/mod_{i}.py" for i in range(400)]
    sys_p, usr_p = build_triage_prompt(
        bug_report="Failure on big module",
        file_tree=file_tree,
        failing_output=huge_log,
        file_snippets={
            "big_module.py": sliced,
            "extra.py": "\n".join(f"{i}: pass" for i in range(1, 3000)),
        },
    )

    assert (len(sys_p) + len(usr_p)) // 4 < 8000
    assert "1: " in usr_p
    assert "[TRUNCATED]" in usr_p
    combined = sys_p + usr_p
    assert "failing_tests" in combined
    assert "implicated_files" in combined
    assert "symptom_summary" in combined


def test_planner_coder_and_schema_repair_prompts() -> None:
    """Verify planner, coder and schema repair prompts include required keys and constraints."""
    triage = TriageReport(
        failing_tests=["tests/test_app.py::test_add"],
        implicated_files=["app.py"],
        symptom_summary="Subtraction used instead of addition",
    )
    sys_p, usr_p = build_planner_prompt(
        bug_report="add(1, 2) returns -1",
        triage=triage,
        file_snippets={"app.py": "1: def add(a, b):\n2:     return a - b"},
    )
    planner_combined = sys_p + usr_p
    assert (len(sys_p) + len(usr_p)) // 4 < 8000
    for key in ("root_cause", "allowed_files", "strategy", "risk_level"):
        assert key in planner_combined
    assert "allow_test_edits" not in planner_combined

    plan = FixPlan(
        root_cause="Operator typo in add",
        allowed_files=["app.py"],
        strategy="Replace subtraction with addition",
        risk_level="low",
    )
    coder_sys, coder_usr = build_coder_prompt(
        plan=plan,
        allowed_file_contents={"app.py": "1: def add(a, b):\n2:     return a - b"},
        feedback="Ensure negative inputs are also handled properly",
    )
    coder_combined = coder_sys + coder_usr
    assert (len(coder_sys) + len(coder_usr)) // 4 < 8000
    for key in ("summary", "edits", "file_path", "search_block", "replace_block", "rationale"):
        assert key in coder_combined
    assert "Ensure negative inputs are also handled properly" in coder_usr
    assert "allow_test_edits" not in coder_combined

    repair_prompt = build_schema_repair_prompt(
        original_user_prompt="Diagnose bug in app.py",
        raw_output='{"bad": 1}',
        validation_error="Field required: failing_tests",
    )
    assert "Diagnose bug in app.py" in repair_prompt
    assert '{"bad": 1}' in repair_prompt
    assert "Field required: failing_tests" in repair_prompt
    assert len(repair_prompt) <= 24000
