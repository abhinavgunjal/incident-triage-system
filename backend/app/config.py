"""Typed application configuration loaded from environment variables / .env."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for the Incident and Log Triage System."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application
    app_env: str = Field(default="development")
    log_level: str = Field(default="INFO")
    api_host: str = Field(default="0.0.0.0")  # noqa: S104 - configurable bind host
    api_port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: str = Field(default="http://localhost:3000")

    # PostgreSQL 16 + pgvector
    database_url: SecretStr = Field(default=SecretStr(""))
    db_pool_min_size: int = Field(default=2, ge=1, le=50)
    db_pool_max_size: int = Field(default=10, ge=1, le=100)
    db_statement_timeout_ms: int = Field(default=5000, ge=100, le=60000)

    # Redis (Upstash TLS)
    redis_url: SecretStr = Field(default=SecretStr(""))
    redis_key_prefix: str = Field(default="triage", min_length=1, max_length=64)

    # LLM & Embeddings (Google Gemini)
    llm_provider: str = Field(default="gemini")
    gemini_api_key: SecretStr = Field(default=SecretStr(""))
    llm_model: str = Field(default="gemini-2.5-flash")
    embedding_model: str = Field(default="gemini-embedding-001")
    embedding_dim: int = Field(default=768, ge=1, le=3072)

    # Bounded Agent & MCP Guardrails
    agent_max_tool_calls: int = Field(default=3, ge=1, le=3)
    agent_node_timeout_seconds: int = Field(default=30, ge=1, le=120)
    retrieval_confidence_threshold: float = Field(default=0.65, ge=0.0, le=1.0)
    mcp_transport: str = Field(default="stdio")
    mcp_read_only: bool = Field(default=True)

    # Webhooks & Write Rate Limiting
    webhook_secret: SecretStr = Field(default=SecretStr(""))
    rate_limit_per_minute: int = Field(default=20, ge=1, le=10000)

    # Observability, Token Cost & Budget Guardrails
    max_tokens_per_run: int = Field(default=25000, ge=500, le=500000)
    daily_token_budget: int = Field(default=0, ge=0, le=100_000_000)
    otel_exporter_otlp_endpoint: str | None = Field(default=None)

    @model_validator(mode="after")
    def _validate_invariants(self) -> Settings:
        if self.db_pool_min_size > self.db_pool_max_size:
            msg = "db_pool_min_size must be <= db_pool_max_size."
            raise ValueError(msg)
        if self.embedding_dim != 768:
            msg = "embedding_dim must be 768 to match VECTOR(768) in schema.sql."
            raise ValueError(msg)
        if not self.mcp_read_only:
            msg = "mcp_read_only must remain True per GEMINI.md Rule 5."
            raise ValueError(msg)
        if self.app_env not in {"development", "test"} and "*" in self.cors_origins_list:
            msg = "Wildcard CORS origin '*' is forbidden outside development/test."
            raise ValueError(msg)
        return self

    @property
    def cors_origins_list(self) -> list[str]:
        """Return non-empty CORS origin strings parsed from comma-separated config."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    def require_database_url(self) -> str:
        """Return non-empty PostgreSQL DSN or raise ValueError."""
        value = self.database_url.get_secret_value().strip()
        if not value:
            msg = "DATABASE_URL is required but not configured."
            raise ValueError(msg)
        return value

    def require_redis_url(self) -> str:
        """Return non-empty Redis URL or raise ValueError."""
        value = self.redis_url.get_secret_value().strip()
        if not value:
            msg = "REDIS_URL is required but not configured."
            raise ValueError(msg)
        if self.app_env not in {"development", "test"} and not value.startswith("rediss://"):
            msg = "REDIS_URL must use rediss:// TLS outside development/test."
            raise ValueError(msg)
        return value

    def require_gemini_api_key(self) -> str:
        """Return non-empty Gemini API key or raise ValueError."""
        value = self.gemini_api_key.get_secret_value().strip()
        if not value:
            msg = "GEMINI_API_KEY is required but not configured."
            raise ValueError(msg)
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()
