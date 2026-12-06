"""Async Ollama and OpenAI-compatible structured LLM client for MultiGents."""

import re
from typing import Any, Generic, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from multigents.config import Settings
from multigents.schemas import ErrorType

T = TypeVar("T", bound=BaseModel)

_FENCE_PATTERN = re.compile(
    r"^\s*```(?:json)?\s*\r?\n?(.*?)\r?\n?```\s*$",
    re.IGNORECASE | re.DOTALL,
)


class LLMResponse(BaseModel, Generic[T]):
    """Validated structured response and token accounting from an LLM call."""

    parsed: T
    raw_text: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class LLMInfraError(Exception):
    """Raised when the LLM endpoint is unreachable, times out or fails at transport/HTTP level."""

    def __init__(
        self,
        message: str,
        error_type: ErrorType = ErrorType.INFRA_LLM_UNAVAILABLE,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message


class LLMSchemaError(Exception):
    """Raised when LLM output is malformed JSON or fails Pydantic validation."""

    def __init__(
        self,
        raw_text: str,
        validation_error: str,
        error_type: ErrorType = ErrorType.SCHEMA_VIOLATION,
    ) -> None:
        super().__init__(validation_error)
        self.error_type = error_type
        self.raw_text = raw_text
        self.validation_error = validation_error


class LLMClient(Protocol):
    """Protocol for structured JSON generation and endpoint health checks."""

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        node_name: str,
    ) -> LLMResponse[T]:
        """Request a structured response validated against response_model."""
        ...

    async def check_health(self) -> tuple[bool, str]:
        """Check whether the configured LLM backend is reachable."""
        ...


def _strip_json_fences(text: str) -> str:
    """Remove optional outer markdown JSON code fences while preserving JSON content."""
    stripped = text.strip()
    match = _FENCE_PATTERN.match(stripped)
    if match:
        return match.group(1).strip()
    return stripped


def _estimate_tokens(text: str) -> int:
    """Estimate token count using a deterministic 4-chars-per-token approximation."""
    return max(1, len(text) // 4)


def _non_negative_int(value: Any) -> int | None:
    """Return value when it is a non-negative integer (excluding booleans)."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _extract_token_usage(
    data: dict[str, Any],
    system_prompt: str,
    user_prompt: str,
    raw_text: str,
) -> tuple[int, int, int]:
    """Extract token counts from OpenAI usage payload or fall back to char estimates."""
    est_prompt = _estimate_tokens(f"{system_prompt}\n{user_prompt}")
    est_completion = _estimate_tokens(raw_text)

    usage = data.get("usage")
    if not isinstance(usage, dict):
        return est_prompt, est_completion, est_prompt + est_completion

    prompt_tokens = _non_negative_int(usage.get("prompt_tokens"))
    completion_tokens = _non_negative_int(usage.get("completion_tokens"))
    total_tokens = _non_negative_int(usage.get("total_tokens"))

    resolved_prompt = prompt_tokens if prompt_tokens is not None else est_prompt
    resolved_completion = (
        completion_tokens if completion_tokens is not None else est_completion
    )
    resolved_total = (
        total_tokens
        if total_tokens is not None
        else resolved_prompt + resolved_completion
    )
    return resolved_prompt, resolved_completion, resolved_total


class OllamaOpenAIClient:
    """Async client targeting Ollama /v1 or any OpenAI-compatible chat completions API."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout_sec: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_sec = timeout_sec
        self.transport = transport

    @classmethod
    def from_settings(cls, settings: Settings) -> "OllamaOpenAIClient":
        """Construct a client from application settings."""
        raw_base = (settings.llm_base_url or settings.ollama_base_url).rstrip("/")
        if not settings.llm_base_url and not raw_base.endswith("/v1"):
            raw_base = f"{raw_base}/v1"
        return cls(
            base_url=raw_base,
            model=settings.llm_model,
            api_key=settings.llm_api_key,
            timeout_sec=settings.llm_timeout_sec,
        )

    def _headers(self, *, json_content: bool = False) -> dict[str, str]:
        headers: dict[str, str] = {}
        if json_content:
            headers["Content-Type"] = "application/json"
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        node_name: str,
    ) -> LLMResponse[T]:
        """Send a deterministic JSON-mode chat completion request and validate output."""
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
        }

        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_sec,
                transport=self.transport,
            ) as client:
                response = await client.post(
                    url,
                    json=payload,
                    headers=self._headers(json_content=True),
                )
        except (httpx.TimeoutException, httpx.ConnectError, httpx.RequestError) as exc:
            raise LLMInfraError(f"[{node_name}] LLM request failed: {exc}") from exc

        if response.status_code == 429 or response.status_code >= 500:
            raise LLMInfraError(
                f"[{node_name}] LLM endpoint returned HTTP {response.status_code}: "
                f"{response.text[:300]}"
            )
        if response.status_code >= 400:
            raise LLMInfraError(
                f"[{node_name}] LLM endpoint rejected request with HTTP "
                f"{response.status_code}: {response.text[:300]}"
            )

        try:
            data: Any = response.json()
            if not isinstance(data, dict):
                raise TypeError("response JSON must be an object")
            choices = data["choices"]
            raw_text = choices[0]["message"]["content"]
            if not isinstance(raw_text, str):
                raise TypeError("message.content must be a string")
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMSchemaError(
                raw_text=response.text,
                validation_error=f"[{node_name}] Malformed chat completion envelope: {exc}",
            ) from exc

        cleaned = _strip_json_fences(raw_text)
        try:
            parsed = response_model.model_validate_json(cleaned)
        except (ValidationError, ValueError) as exc:
            raise LLMSchemaError(
                raw_text=raw_text,
                validation_error=str(exc),
            ) from exc

        prompt_tokens, completion_tokens, total_tokens = _extract_token_usage(
            data=data,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            raw_text=raw_text,
        )
        return LLMResponse[T](
            parsed=parsed,
            raw_text=raw_text,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        )

    async def check_health(self) -> tuple[bool, str]:
        """Probe /models with a short timeout to verify backend reachability."""
        url = f"{self.base_url}/models"
        timeout = min(self.timeout_sec, 5.0)
        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                transport=self.transport,
            ) as client:
                response = await client.get(url, headers=self._headers())
        except httpx.HTTPError as exc:
            return False, f"unreachable: {exc}"

        if response.status_code >= 400:
            return False, f"http {response.status_code}"
        return True, f"ok ({self.model})"
