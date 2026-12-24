"""The login limit, request by request (ADR 0006 "Login rate limiting"; spec 5.7).

The simultaneous cases (C9 and its relatives) are in test_auth_concurrency.py.
"""

from collections.abc import AsyncIterator, Callable

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine

from app.core.config import Settings
from app.main import create_app
from tests.auth_support import (
    PASSWORD,
    WRONG_PASSWORD,
    add_attempts,
    attempt_rows,
    audit_rows,
    client_for,
    create_user,
    login,
)


@pytest.fixture
async def app(make_settings: Callable[..., Settings]) -> AsyncIterator[FastAPI]:
    application = create_app(make_settings())
    yield application
    await application.state.database.dispose()


async def test_the_sixth_attempt_after_five_failures_is_refused_with_retry_after(
    app: FastAPI, data_engine: Engine
) -> None:
    user_id = create_user(data_engine)

    async with client_for(app) as client:
        failures = [await login(client, password=WRONG_PASSWORD) for _ in range(5)]
        refused = await login(client)  # even the correct password

    assert [r.status_code for r in failures] == [401] * 5
    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "rate_limited"
    assert 899 <= int(refused.headers["Retry-After"]) <= 900
    [limited] = [r for r in audit_rows(data_engine) if r["action"] == "auth.login_rate_limited"]
    assert limited["entity_id"] == user_id
    assert set(limited["new_values"]) == {"ip_address", "user_agent"}
    assert len(attempt_rows(data_engine)) == 5  # a refused request reserves nothing


async def test_retry_after_counts_down_from_the_oldest_counted_attempt(
    app: FastAPI, data_engine: Engine
) -> None:
    create_user(data_engine)
    add_attempts(data_engine, 1, age_seconds=600)
    add_attempts(data_engine, 4, age_seconds=60)

    async with client_for(app) as client:
        refused = await login(client)

    assert refused.status_code == 429
    assert 299 <= int(refused.headers["Retry-After"]) <= 301


async def test_attempts_older_than_the_window_do_not_count_and_are_cleaned_up(
    app: FastAPI, data_engine: Engine
) -> None:
    create_user(data_engine)
    add_attempts(data_engine, 5, age_seconds=901)
    add_attempts(data_engine, 3, email="other@example.com", ip="10.0.0.9", age_seconds=1000)

    async with client_for(app) as client:
        response = await login(client, password=WRONG_PASSWORD)

    assert response.status_code == 401
    # The failure deleted every expired row, of any email; only its own row remains.
    [remaining] = attempt_rows(data_engine)
    assert remaining["failed_at"] is not None


async def test_success_clears_failures_but_not_attempts_in_progress(
    app: FastAPI, data_engine: Engine
) -> None:
    create_user(data_engine)
    add_attempts(data_engine, 3)  # failed
    add_attempts(data_engine, 1, failed=False)  # another request, still checking

    async with client_for(app) as client:
        assert (await login(client)).status_code == 200

    [remaining] = attempt_rows(data_engine)
    assert remaining["failed_at"] is None


async def test_an_interrupted_attempt_stays_counted(app: FastAPI, data_engine: Engine) -> None:
    create_user(data_engine)
    add_attempts(data_engine, 4)
    add_attempts(data_engine, 1, failed=False)  # e.g. a crash between reserving and checking

    async with client_for(app) as client:
        response = await login(client)

    assert response.status_code == 429


async def test_limits_are_per_email_and_ip(app: FastAPI, data_engine: Engine) -> None:
    create_user(data_engine, email="owner@example.com")
    create_user(data_engine, email="staff@example.com")
    add_attempts(data_engine, 5, email="owner@example.com", ip="127.0.0.1")

    async with client_for(app, ip="127.0.0.1") as same_ip:
        assert (await login(same_ip, email="owner@example.com")).status_code == 429
        assert (await login(same_ip, email="staff@example.com")).status_code == 200
    async with client_for(app, ip="10.1.2.3") as other_ip:
        assert (await login(other_ip, email="owner@example.com")).status_code == 200

    # The success from another IP did not clear the first IP's failures.
    from_first_ip = [row for row in attempt_rows(data_engine) if row["ip"] == "127.0.0.1"]
    assert len(from_first_ip) == 5


async def test_ipv6_clients_are_limited_too(app: FastAPI, data_engine: Engine) -> None:
    create_user(data_engine)

    async with client_for(app, ip="2001:db8::1") as client:
        for _ in range(5):
            await login(client, password=WRONG_PASSWORD)
        refused = await login(client, password=PASSWORD)

    assert refused.status_code == 429
    assert {row["ip"] for row in attempt_rows(data_engine)} == {"2001:db8::1"}


async def test_the_configured_threshold_and_window_are_used(
    make_settings: Callable[..., Settings], data_engine: Engine
) -> None:
    app = create_app(make_settings(login_max_failed_attempts=2, login_attempt_window_seconds=60))
    create_user(data_engine)
    try:
        async with client_for(app) as client:
            first = [await login(client, password=WRONG_PASSWORD) for _ in range(2)]
            refused = await login(client)
    finally:
        await app.state.database.dispose()

    assert [r.status_code for r in first] == [401, 401]
    assert refused.status_code == 429
    assert 59 <= int(refused.headers["Retry-After"]) <= 60
