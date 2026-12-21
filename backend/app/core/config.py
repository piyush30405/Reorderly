"""Application settings, loaded from environment variables (NFR-12)."""

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import URL, make_url

Environment = Literal["development", "test", "production"]

DATABASE_DRIVERNAME = "postgresql+psycopg"


class Settings(BaseSettings):
    """Runtime configuration.

    Every value can be overridden through an environment variable of the same name
    (case-insensitive). Secrets such as the database password are never hardcoded.

    The database connection is configured from separate parts (``POSTGRES_HOST``,
    ``POSTGRES_PORT``, ``POSTGRES_USER``, ``POSTGRES_PASSWORD``, ``POSTGRES_DB``) and
    assembled with SQLAlchemy's ``URL.create()``, so passwords may contain URL-reserved
    characters such as ``@ : / # ? %`` without encoding. ``DATABASE_URL`` remains
    available as an explicit full-URL override; it must then be correctly URL-encoded.
    """

    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    app_name: str = "Reorderly"
    app_version: str = "0.1.0"
    environment: Environment = "development"
    log_level: str = "INFO"

    api_v1_prefix: str = "/api/v1"

    # Database connection, preferred form: individual parts.
    postgres_host: str | None = None
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_user: str | None = None
    postgres_password: SecretStr | None = None
    postgres_db: str | None = None

    # Optional full-URL override, e.g. postgresql+psycopg://user:pass@host:5432/db
    database_url: str | None = Field(
        default=None, description="Full SQLAlchemy URL override (psycopg driver)."
    )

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
    def _require_psycopg_driver(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith(f"{DATABASE_DRIVERNAME}://"):
            raise ValueError(f"DATABASE_URL must use the '{DATABASE_DRIVERNAME}://' scheme")
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @model_validator(mode="after")
    def _require_database_configuration(self) -> "Settings":
        if self.database_url is None:
            missing = [
                name
                for name, value in (
                    ("POSTGRES_HOST", self.postgres_host),
                    ("POSTGRES_USER", self.postgres_user),
                    ("POSTGRES_DB", self.postgres_db),
                )
                if not value
            ]
            if missing:
                raise ValueError(
                    "Database is not configured: set DATABASE_URL or " + ", ".join(missing)
                )
        return self

    @property
    def sqlalchemy_database_url(self) -> URL:
        """The database URL as a SQLAlchemy ``URL`` object (never a hand-built string)."""
        if self.database_url is not None:
            return make_url(self.database_url)
        return URL.create(
            drivername=DATABASE_DRIVERNAME,
            username=self.postgres_user,
            password=(
                self.postgres_password.get_secret_value() if self.postgres_password else None
            ),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings instance."""
    return Settings()
