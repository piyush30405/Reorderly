"""POST /auth/login: credentials, responses, audit, hashing and atomicity (ADR 0006)."""

import dataclasses
import json
import logging
from collections.abc import AsyncIterator, Callable

import psycopg
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import Engine, event, text

from app.core.config import Settings
from app.core.security import decode_access_token, verify_password_sync
from app.main import create_app
from app.modules.auth import service
from app.modules.auth.models import UserRole
from tests.auth_support import (
    OUTDATED_HASHER,
    PASSWORD,
    WRONG_PASSWORD,
    add_attempts,
    attempt_rows,
    audit_rows,
    client_for,
    create_user,
    login,
    password_hash_of,
)


@pytest.fixture
async def app(make_settings: Callable[..., Settings]) -> AsyncIterator[FastAPI]:
    application = create_app(make_settings())
    yield application
    await application.state.database.dispose()


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with client_for(app) as http:
        yield http


# --- Success --------------------------------------------------------------------------------


async def test_correct_credentials_return_a_token_and_the_public_profile(
    client: AsyncClient, app: FastAPI, data_engine: Engine
) -> None:
    user_id = create_user(data_engine, role=UserRole.INVENTORY_STAFF, full_name="Asha Rao")

    response = await login(client, email="  Owner@Example.COM ")  # normalised like any email

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert "set-cookie" not in response.headers  # the refresh cookie arrives in M4
    body = response.json()
    assert set(body) == {"access_token", "token_type", "expires_in", "user"}
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 900
    assert body["user"] == {
        "id": str(user_id),
        "full_name": "Asha Rao",
        "email": "owner@example.com",
        "role": "INVENTORY_STAFF",
        "is_active": True,
    }
    claims = decode_access_token(body["access_token"], app.state.settings)
    assert claims.user_id == user_id
    assert claims.role == "INVENTORY_STAFF"
    assert "argon2" not in response.text


async def test_success_is_audited_and_clears_the_reservation(
    client: AsyncClient, data_engine: Engine
) -> None:
    user_id = create_user(data_engine)

    await login(client, headers={"User-Agent": "TestBrowser/1.0"})

    [row] = audit_rows(data_engine)
    assert row["action"] == "auth.login_succeeded"
    assert (row["entity_type"], row["entity_id"], row["user_id"]) == ("user", user_id, user_id)
    assert row["new_values"] == {"ip_address": "127.0.0.1"}
    assert attempt_rows(data_engine) == []


async def test_no_refresh_session_is_created_yet(client: AsyncClient, data_engine: Engine) -> None:
    create_user(data_engine)

    await login(client)

    with data_engine.connect() as conn:
        families = conn.execute(text("SELECT count(*) FROM refresh_token_families")).scalar()
        tokens = conn.execute(text("SELECT count(*) FROM refresh_tokens")).scalar()
    assert (families, tokens) == (0, 0)


# --- Failure: one response for every reason ----------------------------------------------------


async def test_unknown_email_wrong_password_and_inactive_account_look_the_same(
    client: AsyncClient, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_user(data_engine, email="active@example.com")
    create_user(data_engine, email="inactive@example.com", is_active=False)
    dummy_checks: list[str] = []
    real_dummy = service.verify_dummy_password

    async def counting_dummy(password: str) -> None:
        dummy_checks.append("dummy")
        await real_dummy(password)

    monkeypatch.setattr(service, "verify_dummy_password", counting_dummy)

    responses = [
        await login(client, email="nobody@example.com"),
        await login(client, email="active@example.com", password=WRONG_PASSWORD),
        await login(client, email="inactive@example.com"),  # the correct password
    ]

    assert {r.status_code for r in responses} == {401}
    assert len({r.text for r in responses}) == 1
    assert responses[0].json() == {
        "error": {
            "code": "invalid_credentials",
            "message": "Email or password is incorrect.",
            "details": None,
        }
    }
    assert "www-authenticate" not in responses[0].headers
    assert dummy_checks == ["dummy"]  # unknown email still pays for one verification


async def test_failure_is_audited_without_the_email_and_marks_the_attempt(
    client: AsyncClient, data_engine: Engine
) -> None:
    user_id = create_user(data_engine)

    await login(client, password=WRONG_PASSWORD)
    await login(client, email="nobody@example.com")

    rows = audit_rows(data_engine)
    assert [row["action"] for row in rows] == ["auth.login_failed", "auth.login_failed"]
    assert [row["entity_id"] for row in rows] == [user_id, None]
    for row in rows:
        assert row["user_id"] is None
        assert row["new_values"] == {"ip_address": "127.0.0.1"}
        # Owner decision Q3: the attempted email is never stored.
        assert "@example.com" not in json.dumps(row, default=str)
    attempts = attempt_rows(data_engine)
    assert len(attempts) == 2
    assert all(row["failed_at"] is not None for row in attempts)


def test_client_info_audit_context_holds_only_the_ip() -> None:
    client = service.ClientInfo.from_peer("203.0.113.7")

    assert client.audit_context() == {"ip_address": "203.0.113.7"}
    assert [field.name for field in dataclasses.fields(client)] == ["ip"]


# The User-Agent is free text the client controls. No filter can recognise every password,
# so it must never be stored, whatever it contains (PR #2 security review).
_USER_AGENTS = {
    "plain-password": "hunter2-is-my-password",
    "mixed-password": "Tr0ub4dor&3!xQ#9z%Lk",
    "jwt-shaped": "curl/8.0 eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.c2lnbmF0dXJlLXZhbHVl",
    "argon2-shaped": "$argon2id$v=19$m=65536,t=3,p=4$c29tZXNhbHQ$c29tZWhhc2h2YWx1ZQ",
    "very-long": "Mozilla/5.0 " + "A1b2C3d4" * 300 + " secret-password-at-the-end",
    "browser": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}


@pytest.mark.parametrize("user_agent", _USER_AGENTS.values(), ids=_USER_AGENTS.keys())
async def test_the_user_agent_is_never_stored_in_authentication_audit_events(
    client: AsyncClient,
    data_engine: Engine,
    caplog: pytest.LogCaptureFixture,
    user_agent: str,
) -> None:
    create_user(data_engine)
    headers = {"User-Agent": user_agent}

    with caplog.at_level(logging.DEBUG):
        assert (await login(client, headers=headers)).status_code == 200
        assert (await login(client, password=WRONG_PASSWORD, headers=headers)).status_code == 401
        add_attempts(data_engine, 4)  # with the failure above: the limit is reached
        assert (await login(client, headers=headers)).status_code == 429

    rows = audit_rows(data_engine)
    assert [row["action"] for row in rows] == [
        "auth.login_succeeded",
        "auth.login_failed",
        "auth.login_rate_limited",
    ]
    for row in rows:
        assert row["new_values"] == {"ip_address": "127.0.0.1"}
        stored = json.dumps(row, default=str)
        assert user_agent not in stored
        assert user_agent[:40] not in stored  # not even a truncated copy
    assert user_agent not in caplog.text


# --- Request validation ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"email": "not-an-email", "password": PASSWORD},
        {"email": "owner@example.com", "password": ""},
        {"email": "owner@example.com", "password": "x" * 129},
        {"email": "owner@example.com"},
        {"password": PASSWORD},
        {"email": "owner@example.com", "password": PASSWORD, "remember_me": True},
        {"email": "a\x00@example.com", "password": PASSWORD},
    ],
    ids=["bad-email", "empty-password", "too-long", "no-password", "no-email", "extra", "nul"],
)
async def test_invalid_requests_are_422_and_reserve_nothing(
    client: AsyncClient, data_engine: Engine, body: dict
) -> None:
    create_user(data_engine)

    response = await client.post("/api/v1/auth/login", json=body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert PASSWORD not in response.text
    assert attempt_rows(data_engine) == []


async def test_the_longest_allowed_password_is_accepted(
    client: AsyncClient, data_engine: Engine
) -> None:
    create_user(data_engine, password="p" * 128)

    assert (await login(client, password="p" * 128)).status_code == 200


# --- Password hashes ---------------------------------------------------------------------------


async def test_an_outdated_hash_is_upgraded_once_on_success(
    client: AsyncClient, data_engine: Engine
) -> None:
    user_id = create_user(data_engine, password_hash=OUTDATED_HASHER.hash(PASSWORD))

    assert (await login(client)).status_code == 200
    upgraded = password_hash_of(data_engine, user_id)
    assert not PasswordHasher().check_needs_rehash(upgraded)
    assert verify_password_sync(upgraded, PASSWORD)

    assert (await login(client)).status_code == 200
    assert password_hash_of(data_engine, user_id) == upgraded  # no second rewrite


async def test_a_failed_login_never_upgrades_the_hash(
    client: AsyncClient, data_engine: Engine
) -> None:
    outdated = OUTDATED_HASHER.hash(PASSWORD)
    user_id = create_user(data_engine, password_hash=outdated)

    await login(client, password=WRONG_PASSWORD)

    assert password_hash_of(data_engine, user_id) == outdated


async def test_a_password_below_the_current_policy_still_signs_in_without_a_rehash(
    client: AsyncClient, data_engine: Engine
) -> None:
    legacy = OUTDATED_HASHER.hash("short1")  # set before the 12-character policy
    user_id = create_user(data_engine, password_hash=legacy)

    assert (await login(client, password="short1")).status_code == 200
    assert password_hash_of(data_engine, user_id) == legacy


async def test_the_user_row_is_locked_for_no_key_update_never_for_update(
    client: AsyncClient, app: FastAPI, data_engine: Engine
) -> None:
    create_user(data_engine)
    statements: list[str] = []

    def capture(*args: object) -> None:
        statement = args[2]  # (conn, cursor, statement, parameters, context, executemany)
        assert isinstance(statement, str)
        statements.append(" ".join(statement.split()))

    sync_engine = app.state.database.engine.sync_engine
    event.listen(sync_engine, "before_cursor_execute", capture)
    try:
        assert (await login(client)).status_code == 200
        assert (await login(client, password=WRONG_PASSWORD)).status_code == 401
    finally:
        event.remove(sync_engine, "before_cursor_execute", capture)

    on_users = [s for s in statements if "FROM users" in s and " FOR " in s]
    assert on_users, "the session transaction must lock the user row"
    for statement in on_users:
        assert "FOR NO KEY UPDATE" in statement
        assert "FOR UPDATE" not in statement.replace("FOR NO KEY UPDATE", "")


# --- Atomicity ---------------------------------------------------------------------------------


async def test_a_failure_inside_the_session_transaction_rolls_everything_back(
    client: AsyncClient, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    outdated = OUTDATED_HASHER.hash(PASSWORD)
    user_id = create_user(data_engine, password_hash=outdated)
    add_failed = text(
        "INSERT INTO login_attempts (email, ip_address, failed_at) "
        "VALUES ('owner@example.com', '127.0.0.1', now())"
    )
    with data_engine.begin() as conn:
        conn.execute(add_failed)

    async def broken_record(*args: object, **kwargs: object) -> None:
        raise RuntimeError("audit write failed")

    monkeypatch.setattr(service, "record", broken_record)

    response = await login(client)

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    # The upgrade, the cleared failures and the audit row all rolled back together.
    assert password_hash_of(data_engine, user_id) == outdated
    attempts = attempt_rows(data_engine)
    assert len(attempts) == 2  # the earlier failure and this request's reservation
    assert audit_rows(data_engine) == []


# --- Logs ----------------------------------------------------------------------------------------


async def test_no_password_or_token_reaches_the_logs(
    client: AsyncClient, data_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    create_user(data_engine)
    with caplog.at_level(logging.DEBUG):
        token = (await login(client)).json()["access_token"]
        await login(client, password=WRONG_PASSWORD)
        await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}x"})

    assert PASSWORD not in caplog.text
    assert WRONG_PASSWORD not in caplog.text
    assert token not in caplog.text
    assert token.split(".")[2] not in caplog.text  # not even the signature


# Values that appear only as bound parameters of the statements below, so finding any of them
# in a log or a response means SQLAlchemy put the parameters into an error message.
_SENSITIVE_EMAIL = "sensitive.owner@example.com"
_SENSITIVE_IP = "203.0.113.77"


@pytest.mark.parametrize(
    "failing_statement",
    [
        "INSERT INTO login_attempts",  # reserve: email and IP
        "UPDATE users SET password_hash",  # the hash upgrade: the new Argon2id hash
        "DELETE FROM login_attempts",  # clearing after success: email and IP
    ],
    ids=["reserve", "hash-upgrade", "clear-attempts"],
)
async def test_an_unexpected_database_error_never_exposes_bound_parameters(
    app: FastAPI,
    data_engine: Engine,
    caplog: pytest.LogCaptureFixture,
    failing_statement: str,
) -> None:
    create_user(data_engine, email=_SENSITIVE_EMAIL, password_hash=OUTDATED_HASHER.hash(PASSWORD))

    # Simulates the driver failing while executing the statement (a dropped connection, for
    # example). "do_execute" runs where the real cursor.execute() would, so SQLAlchemy wraps
    # this error exactly as it wraps one from the database. Other statements run normally
    # (returning None lets the dialect execute them).
    def fail(_cursor: object, statement: str, *_rest: object) -> None:
        if " ".join(statement.split()).startswith(failing_statement):
            raise psycopg.OperationalError("simulated database failure")

    sync_engine = app.state.database.engine.sync_engine
    event.listen(sync_engine, "do_execute", fail)
    try:
        with caplog.at_level(logging.DEBUG):
            async with client_for(app, ip=_SENSITIVE_IP) as http:
                response = await login(http, email=_SENSITIVE_EMAIL)
    finally:
        event.remove(sync_engine, "do_execute", fail)

    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "internal_error",
            "message": "An unexpected error occurred",
            "details": None,
        }
    }
    # The failure went through SQLAlchemy and was logged, with its parameters withheld.
    assert "simulated database failure" in caplog.text
    assert "SQL parameters hidden" in caplog.text
    for exposed in (caplog.text, response.text):
        assert _SENSITIVE_EMAIL not in exposed
        assert _SENSITIVE_IP not in exposed
        assert "$argon2" not in exposed
        assert PASSWORD not in exposed
