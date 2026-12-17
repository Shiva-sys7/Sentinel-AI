from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SENTINEL_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://sentinel:sentinel@localhost:5432/sentinel"
    db_pool_size: int = 10
    db_max_overflow: int = 10

    # Set false only for plain-http local development.
    cookie_secure: bool = True
    session_hours: int = 12
    demo_mode: bool = False

    ingest_rate_per_second: float = 2000
    ingest_burst: float = 10_000
    login_attempts_per_minute: float = 10

    # AI. Everything works with no key: the local analyzer and embedder are deterministic.
    anthropic_api_key: SecretStr | None = None
    llm_model: str = "claude-sonnet-5-5"
    llm_timeout_seconds: float = 45
    llm_daily_token_budget: int = 2_000_000
    analysis_debounce_seconds: float = 3

    embedding_provider: Literal["local", "http"] = "local"
    # Any OpenAI-compatible /embeddings endpoint (OpenAI, Ollama, vLLM, ...).
    embedding_url: str | None = None
    embedding_model: str | None = None
    embedding_api_key: SecretStr | None = None
    embedding_min_similarity: float = 0.4  # tune for your model with evals/run.py

    correlation_threshold: float = 0.7
    correlation_window_minutes: float = 10
    correlation_repeat_minutes: float = 20

    worker_concurrency: int = 4
    job_lease_seconds: int = 60


@lru_cache
def get_settings() -> Settings:
    return Settings()
