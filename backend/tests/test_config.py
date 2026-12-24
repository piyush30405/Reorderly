"""Settings validation (NFR-12: configuration comes from the environment)."""

import pytest
from pydantic import ValidationError
from sqlalchemy.engine import make_url

from app.core.config import Settings

# Covers every character that would corrupt a hand-built URL string.
SPECIAL_PASSWORD = "p@ss:w/rd#?%&=+ $é"

DATABASE_ENV_VARS = (
    "DATABASE_URL",
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_DB",
)


@pytest.fixture
def clean_database_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Remove database settings inherited from the container environment."""
    for name in DATABASE_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _special_settings() -> Settings:
    return Settings(
        postgres_host="db",
        postgres_user="reorderly",
        postgres_password=SPECIAL_PASSWORD,
        postgres_db="reorderly",
    )


def test_builds_url_from_parts_with_special_character_password(
    clean_database_env: pytest.MonkeyPatch,
) -> None:
    clean_database_env.setenv("POSTGRES_HOST", "db")
    clean_database_env.setenv("POSTGRES_PORT", "5432")
    clean_database_env.setenv("POSTGRES_USER", "reorderly")
    clean_database_env.setenv("POSTGRES_PASSWORD", SPECIAL_PASSWORD)
    clean_database_env.setenv("POSTGRES_DB", "reorderly")

    url = Settings().sqlalchemy_database_url

    assert url.drivername == "postgresql+psycopg"
    assert url.username == "reorderly"
    assert url.password == SPECIAL_PASSWORD
    assert url.host == "db"
    assert url.port == 5432
    assert url.database == "reorderly"


def test_rendered_url_round_trips_special_character_password() -> None:
    # The URL object escapes reserved characters when rendered, so code that needs a
    # string form still gets back exactly the same credentials and host.
    rendered = _special_settings().sqlalchemy_database_url.render_as_string(hide_password=False)
    reparsed = make_url(rendered)

    assert reparsed.password == SPECIAL_PASSWORD
    assert reparsed.host == "db"
    assert reparsed.database == "reorderly"


def test_password_is_not_exposed_in_repr_or_url_string() -> None:
    settings = _special_settings()

    assert SPECIAL_PASSWORD not in repr(settings)
    assert SPECIAL_PASSWORD not in str(settings.sqlalchemy_database_url)


def test_database_url_override_takes_precedence(clean_database_env: pytest.MonkeyPatch) -> None:
    clean_database_env.setenv("POSTGRES_HOST", "ignored-host")
    clean_database_env.setenv("POSTGRES_USER", "ignored")
    clean_database_env.setenv("POSTGRES_DB", "ignored")
    clean_database_env.setenv("DATABASE_URL", "postgresql+psycopg://u:p@override:6543/other")

    url = Settings().sqlalchemy_database_url

    assert (url.host, url.port, url.database) == ("override", 6543, "other")


def test_missing_database_configuration_is_rejected(
    clean_database_env: pytest.MonkeyPatch,
) -> None:
    clean_database_env.setenv("POSTGRES_HOST", "db")

    with pytest.raises(ValidationError, match="POSTGRES_USER, POSTGRES_DB"):
        Settings()


def test_rejects_database_url_without_psycopg_driver() -> None:
    with pytest.raises(ValidationError, match="postgresql\\+psycopg"):
        Settings(database_url="postgresql://user:pw@db:5432/reorderly")


def test_reads_settings_from_environment(clean_database_env: pytest.MonkeyPatch) -> None:
    clean_database_env.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db:5432/reorderly")
    clean_database_env.setenv("ENVIRONMENT", "production")
    clean_database_env.setenv("JWT_SECRET_KEY", "k" * 32)

    settings = Settings()

    assert settings.database_url == "postgresql+psycopg://u:p@db:5432/reorderly"
    assert settings.environment == "production"


def test_cors_origins_accept_comma_separated_values(
    clean_database_env: pytest.MonkeyPatch,
) -> None:
    clean_database_env.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db:5432/reorderly")
    clean_database_env.setenv("CORS_ORIGINS", "http://localhost:5173, http://127.0.0.1:5173")

    settings = Settings()

    assert settings.cors_origins == ["http://localhost:5173", "http://127.0.0.1:5173"]
