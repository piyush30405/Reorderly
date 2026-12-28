"""Application settings, loaded from environment variables (NFR-12)."""

import secrets
from functools import lru_cache
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, PrivateAttr, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import URL, make_url

Environment = Literal["development", "test", "production"]

DATABASE_DRIVERNAME = "postgresql+psycopg"

JWT_SECRET_KEY_MIN_LENGTH = 32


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

    # hide_input_in_errors: validation errors must never echo secret values.
    model_config = SettingsConfigDict(
        env_file=None, extra="ignore", case_sensitive=False, hide_input_in_errors=True
    )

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

    # Authentication (docs/adr/0006). Required in test and production; generated per
    # process in development when unset.
    jwt_secret_key: SecretStr | None = None
    jwt_access_token_ttl_seconds: int = Field(default=900, gt=0)
    refresh_token_ttl_days: int = Field(default=7, gt=0)
    refresh_cookie_secure: bool = True
    login_max_failed_attempts: int = Field(default=5, gt=0)
    login_attempt_window_seconds: int = Field(default=900, gt=0)

    # Store locale (docs/adr/0007).
    store_timezone: str = "Asia/Kolkata"
    store_currency: Literal["INR"] = "INR"

    _jwt_secret_key_generated: bool = PrivateAttr(default=False)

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

    @field_validator("jwt_secret_key", mode="before")
    @classmethod
    def _empty_secret_is_unset(cls, value: object) -> object:
        # Docker Compose passes an unset ${JWT_SECRET_KEY:-} through as "".
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        return None if raw == "" else value

    @field_validator("jwt_secret_key")
    @classmethod
    def _require_long_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < JWT_SECRET_KEY_MIN_LENGTH:
            raise ValueError(
                f"JWT_SECRET_KEY must be at least {JWT_SECRET_KEY_MIN_LENGTH} characters"
            )
        return value

    @field_validator("store_timezone")
    @classmethod
    def _require_known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        # OSError: names such as "Asia" resolve to a directory rather than a zone file.
        except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
            raise ValueError(
                f"STORE_TIMEZONE must be an IANA time zone name such as 'Asia/Kolkata', "
                f"not {value!r}"
            ) from exc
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

    @model_validator(mode="after")
    def _apply_authentication_rules(self) -> "Settings":
        if self.environment == "production" and not self.refresh_cookie_secure:
            raise ValueError("REFRESH_COOKIE_SECURE=false is not allowed in production")
        if self.jwt_secret_key is None:
            if self.environment != "development":
                raise ValueError(f"JWT_SECRET_KEY is required when ENVIRONMENT={self.environment}")
            self.jwt_secret_key = SecretStr(secrets.token_urlsafe(48))
            self._jwt_secret_key_generated = True
        return self

    @property
    def jwt_secret_key_generated(self) -> bool:
        """True when no JWT_SECRET_KEY was set and a per-process key was generated."""
        return self._jwt_secret_key_generated

    @property
    def jwt_secret(self) -> str:
        """The usable signing key: configured, or generated in development."""
        assert self.jwt_secret_key is not None  # guaranteed by _apply_authentication_rules
        return self.jwt_secret_key.get_secret_value()

    @property
    def store_zone(self) -> ZoneInfo:
        return ZoneInfo(self.store_timezone)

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
