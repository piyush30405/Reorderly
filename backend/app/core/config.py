"""Application settings, loaded from environment variables (NFR-12)."""

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

Environment = Literal["development", "test", "production"]


class Settings(BaseSettings):
    """Runtime configuration.

    Every value can be overridden through an environment variable of the same name
    (case-insensitive). Secrets such as the database password are never hardcoded:
    they arrive through ``DATABASE_URL``.
    """

    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    app_name: str = "Reorderly"
    app_version: str = "0.1.0"
    environment: Environment = "development"
    log_level: str = "INFO"

    api_v1_prefix: str = "/api/v1"

    # SQLAlchemy URL using the psycopg 3 driver, e.g.
    # postgresql+psycopg://user:password@db:5432/reorderly
    database_url: str = Field(..., description="SQLAlchemy database URL (psycopg driver).")
    database_connect_timeout_seconds: int = Field(default=5, ge=1, le=60)
    database_pool_size: int = Field(default=5, ge=1)
    database_echo: bool = False

    # Readiness checks give up after this many seconds so the endpoint never hangs.
    readiness_timeout_seconds: float = Field(default=3.0, gt=0, le=30)

    # Comma-separated in the environment: CORS_ORIGINS="http://a,http://b"
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173"]
    )

    @field_validator("database_url")
    @classmethod
    def _require_psycopg_driver(cls, value: str) -> str:
        if not value.startswith("postgresql+psycopg://"):
            raise ValueError("DATABASE_URL must use the 'postgresql+psycopg://' scheme")
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings instance."""
    return Settings()  # type: ignore[call-arg]  # values come from the environment
