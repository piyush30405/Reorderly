"""Settings validation (NFR-12: configuration comes from the environment)."""

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_rejects_database_url_without_psycopg_driver() -> None:
    with pytest.raises(ValidationError, match="postgresql\\+psycopg"):
        Settings(database_url="postgresql://user:pw@db:5432/reorderly")


def test_reads_database_url_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db:5432/reorderly")
    monkeypatch.setenv("ENVIRONMENT", "production")

    settings = Settings()  # type: ignore[call-arg]

    assert settings.database_url == "postgresql+psycopg://u:p@db:5432/reorderly"
    assert settings.environment == "production"


def test_cors_origins_accept_comma_separated_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db:5432/reorderly")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:5173, http://127.0.0.1:5173")

    settings = Settings()  # type: ignore[call-arg]

    assert settings.cors_origins == ["http://localhost:5173", "http://127.0.0.1:5173"]
