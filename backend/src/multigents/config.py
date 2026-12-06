"""Application settings for MultiGents loaded from environment variables."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    """Runtime configuration for local Ollama, PostgreSQL, sandbox and worker queue."""

    ollama_base_url: str = "http://localhost:11434"
    llm_base_url: str | None = None
    llm_api_key: str = "ollama"
    llm_model: str = "qwen2.5:7b"
    llm_timeout_sec: float = 120.0
    postgres_dsn: str = "postgresql://multigents:multigents@localhost:5432/multigents"
    sandbox_image: str = "multigents-sandbox:latest"
    worker_concurrency: int = 1
    data_dir: Path = _REPO_ROOT / "data"

    model_config = SettingsConfigDict(
        env_file=(_REPO_ROOT / ".env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def runs_dir(self) -> Path:
        """Return directory where isolated run workspaces and patches are stored."""
        return self.data_dir / "runs"


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
