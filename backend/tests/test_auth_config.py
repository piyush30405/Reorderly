"""Authentication and store settings (ADR 0006 "Secret configuration", ADR 0007)."""

import logging

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.main import create_app

DB_URL = "postgresql+psycopg://u:db-password-must-not-leak@db:5432/reorderly"
SECRET = "s" * 32

NEW_ENV_VARS = (
    "ENVIRONMENT",
    "JWT_SECRET_KEY",
    "JWT_ACCESS_TOKEN_TTL_SECONDS",
    "REFRESH_TOKEN_TTL_DAYS",
    "REFRESH_COOKIE_SECURE",
    "LOGIN_MAX_FAILED_ATTEMPTS",
    "LOGIN_ATTEMPT_WINDOW_SECONDS",
    "STORE_TIMEZONE",
    "STORE_CURRENCY",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in NEW_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def make(**values: object) -> Settings:
    return Settings(database_url=DB_URL, **values)


def test_defaults() -> None:
    settings = make()

    assert settings.environment == "development"
    assert settings.jwt_access_token_ttl_seconds == 900
    assert settings.refresh_token_ttl_days == 7
    assert settings.refresh_cookie_secure is True
    assert settings.login_max_failed_attempts == 5
    assert settings.login_attempt_window_seconds == 900
    assert settings.store_timezone == "Asia/Kolkata"
    assert settings.store_zone.key == "Asia/Kolkata"
    assert settings.store_currency == "INR"


@pytest.mark.parametrize("environment", ["test", "production"])
@pytest.mark.parametrize("secret", [None, ""])
def test_jwt_key_is_required_outside_development(environment: str, secret: str | None) -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY is required") as caught:
        make(environment=environment, jwt_secret_key=secret)

    assert "db-password-must-not-leak" not in str(caught.value)


@pytest.mark.parametrize("environment", ["development", "test", "production"])
def test_short_jwt_key_is_rejected_without_echoing_it(environment: str) -> None:
    short = "short-secret-value"

    with pytest.raises(ValidationError, match="at least 32 characters") as caught:
        make(environment=environment, jwt_secret_key=short)

    assert short not in str(caught.value)


def test_configured_key_is_used_and_hidden() -> None:
    settings = make(environment="production", jwt_secret_key=SECRET)

    assert settings.jwt_secret == SECRET
    assert settings.jwt_secret_key_generated is False
    assert SECRET not in repr(settings)


def test_development_generates_a_key_when_the_variable_is_empty(
    clean_env: pytest.MonkeyPatch,
) -> None:
    clean_env.setenv("JWT_SECRET_KEY", "")

    first, second = make(), make()

    assert first.jwt_secret_key_generated is True
    assert len(first.jwt_secret) >= 32
    assert first.jwt_secret != second.jwt_secret


@pytest.mark.parametrize("configured", [None, SECRET])
async def test_generated_key_is_warned_about_without_logging_it(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, configured: str | None
) -> None:
    # configure_logging replaces the root handlers, which would detach caplog.
    monkeypatch.setattr("app.main.configure_logging", lambda level: None)
    settings = make(jwt_secret_key=configured)

    with caplog.at_level(logging.WARNING, logger="app.main"):
        app = create_app(settings)
    await app.state.database.dispose()

    warnings = [r for r in caplog.records if "JWT_SECRET_KEY" in r.getMessage()]
    assert len(warnings) == (1 if configured is None else 0)
    assert settings.jwt_secret not in caplog.text


def test_insecure_refresh_cookie_is_refused_in_production() -> None:
    with pytest.raises(ValidationError, match="REFRESH_COOKIE_SECURE") as caught:
        make(environment="production", jwt_secret_key=SECRET, refresh_cookie_secure=False)

    assert SECRET not in str(caught.value)


@pytest.mark.parametrize("environment", ["development", "test"])
def test_insecure_refresh_cookie_is_allowed_outside_production(environment: str) -> None:
    settings = make(environment=environment, jwt_secret_key=SECRET, refresh_cookie_secure=False)

    assert settings.refresh_cookie_secure is False


@pytest.mark.parametrize("name", ["Mars/Olympus", "Asia", "", "+05:30", "../etc/passwd"])
def test_invalid_timezone_is_rejected(name: str) -> None:
    with pytest.raises(ValidationError, match="STORE_TIMEZONE must be an IANA time zone"):
        make(store_timezone=name)


def test_only_inr_is_accepted() -> None:
    with pytest.raises(ValidationError, match="store_currency"):
        make(store_currency="USD")


@pytest.mark.parametrize(
    "field",
    [
        "jwt_access_token_ttl_seconds",
        "refresh_token_ttl_days",
        "login_max_failed_attempts",
        "login_attempt_window_seconds",
    ],
)
def test_durations_and_limits_must_be_positive(field: str) -> None:
    with pytest.raises(ValidationError, match=field):
        make(**{field: 0})
