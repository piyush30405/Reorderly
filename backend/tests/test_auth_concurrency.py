"""Login races on real PostgreSQL (Phase 2 specification 12.1: C1 and C9, and related races).

Each test forces the order of events by holding the lock the requests need (a user row
lock or the login-attempt advisory lock) on a separate connection, waits until PostgreSQL
shows the requests blocked on it, and then releases it. No sleeps decide the order.
"""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Callable

import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.locks import set_lock_timeout
from app.core.security import hash_password_sync, verify_password_sync
from app.main import create_app
from app.modules.auth import login_attempts
from tests.auth_support import (
    OUTDATED_HASHER,
    PASSWORD,
    WRONG_PASSWORD,
    add_attempts,
    attempt_rows,
    audit_rows,
    client_for,
    create_user,
    holding_attempt_lock,
    holding_user_row,
    login,
    password_hash_of,
    release_attempt_lock,
    wait_for_lock_waiters,
)

USER_ROW_LOCK = "FOR NO KEY UPDATE"
ATTEMPT_LOCK = "pg_advisory_xact_lock"


@pytest.fixture
def app(make_settings: Callable[..., Settings], monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    # Enough connections for every concurrent request to wait on a lock at the same time,
    # and a lock timeout longer than any wait in these tests.
    monkeypatch.setattr("app.core.locks.LOCK_TIMEOUT", "30s")
    return create_app(make_settings(database_pool_size=30))


@pytest.fixture(autouse=True)
async def _dispose(app: FastAPI) -> AsyncIterator[None]:
    yield
    await app.state.database.dispose()


def _actions(engine: Engine) -> Counter[str]:
    return Counter(row["action"] for row in audit_rows(engine))


# --- C1: two correct logins while the stored hash is outdated ------------------------------


async def test_c1_two_correct_logins_both_succeed_and_the_hash_is_upgraded_once(
    app: FastAPI, data_engine: Engine
) -> None:
    user_id = create_user(data_engine, password_hash=OUTDATED_HASHER.hash(PASSWORD))
    original_hash = password_hash_of(data_engine, user_id)

    async with client_for(app) as client:
        with holding_user_row(data_engine, user_id) as holder:
            requests = [asyncio.create_task(login(client)) for _ in range(2)]
            # Both have verified H1 and computed an upgraded hash; both wait for the row.
            await wait_for_lock_waiters(data_engine, 2, USER_ROW_LOCK)
            await asyncio.to_thread(holder.commit)
            responses = await asyncio.gather(*requests)

    # The first stores its upgrade; the second then sees H2 != H1 and verifies against H2.
    # Revision 4's rule (reject whenever the hash changed) failed one of these.
    assert [r.status_code for r in responses] == [200, 200]
    stored = password_hash_of(data_engine, user_id)
    assert stored != original_hash
    assert not PasswordHasher().check_needs_rehash(stored)
    assert verify_password_sync(stored, PASSWORD)
    assert attempt_rows(data_engine) == []
    assert _actions(data_engine) == {"auth.login_succeeded": 2}


# --- C9: twenty simultaneous wrong passwords -----------------------------------------------


async def test_c9_twenty_simultaneous_wrong_passwords_admit_exactly_five(
    app: FastAPI, data_engine: Engine
) -> None:
    user_id = create_user(data_engine)

    async with client_for(app) as client:
        with holding_attempt_lock(data_engine) as holder:
            requests = [
                asyncio.create_task(login(client, password=WRONG_PASSWORD)) for _ in range(20)
            ]
            # All twenty are queued on the attempt lock before any is admitted.
            await wait_for_lock_waiters(data_engine, 20, ATTEMPT_LOCK)
            await asyncio.to_thread(release_attempt_lock, holder)
            responses = await asyncio.gather(*requests)

    statuses = Counter(r.status_code for r in responses)
    assert statuses == {401: 5, 429: 15}
    for response in responses:
        expected = "invalid_credentials" if response.status_code == 401 else "rate_limited"
        assert response.json()["error"]["code"] == expected
        if response.status_code == 429:
            assert 1 <= int(response.headers["Retry-After"]) <= 900

    attempts = attempt_rows(data_engine)
    assert len(attempts) == 5
    assert all(row["failed_at"] is not None for row in attempts)
    assert _actions(data_engine) == {"auth.login_failed": 5, "auth.login_rate_limited": 15}
    for row in audit_rows(data_engine):
        assert row["entity_id"] == user_id
        assert row["user_id"] is None
        assert set(row["new_values"]) == {"ip_address", "user_agent"}


# --- Near the limit -------------------------------------------------------------------------


async def test_after_four_failures_only_one_of_two_correct_logins_gets_through(
    app: FastAPI, data_engine: Engine
) -> None:
    create_user(data_engine)
    add_attempts(data_engine, 4)

    async with client_for(app) as client:
        with holding_attempt_lock(data_engine) as holder:
            requests = [asyncio.create_task(login(client)) for _ in range(2)]
            await wait_for_lock_waiters(data_engine, 2, ATTEMPT_LOCK)
            await asyncio.to_thread(release_attempt_lock, holder)
            responses = await asyncio.gather(*requests)

    # The documented trade-off: an in-progress correct login holds the fifth place.
    assert sorted(r.status_code for r in responses) == [200, 429]
    # The success cleared the four failures and its own reservation.
    assert attempt_rows(data_engine) == []
    assert _actions(data_engine) == {"auth.login_succeeded": 1, "auth.login_rate_limited": 1}


async def test_six_simultaneous_correct_logins_give_five_successes_and_one_429(
    app: FastAPI, data_engine: Engine
) -> None:
    create_user(data_engine)

    async with client_for(app) as client:
        with holding_attempt_lock(data_engine) as holder:
            requests = [asyncio.create_task(login(client)) for _ in range(6)]
            await wait_for_lock_waiters(data_engine, 6, ATTEMPT_LOCK)
            await asyncio.to_thread(release_attempt_lock, holder)
            responses = await asyncio.gather(*requests)

    assert Counter(r.status_code for r in responses) == {200: 5, 429: 1}
    assert attempt_rows(data_engine) == []


# --- Races with a concurrent change to the user ----------------------------------------------


async def test_password_reset_while_login_waits_rejects_the_old_password(
    app: FastAPI, data_engine: Engine
) -> None:
    user_id = create_user(data_engine)
    new_hash = hash_password_sync("a brand new passphrase")

    async with client_for(app) as client:
        with holding_user_row(data_engine, user_id) as holder:
            request = asyncio.create_task(login(client))  # the old password
            await wait_for_lock_waiters(data_engine, 1, USER_ROW_LOCK)

            def reset() -> None:
                holder.execute(
                    text("UPDATE users SET password_hash = :hash WHERE id = :id"),
                    {"hash": new_hash, "id": user_id},
                )
                holder.commit()

            await asyncio.to_thread(reset)
            response = await request

    # H2 != H1, and the old password does not match H2: no session from an old password.
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"
    assert password_hash_of(data_engine, user_id) == new_hash
    assert _actions(data_engine) == {"auth.login_failed": 1}
    [attempt] = attempt_rows(data_engine)
    assert attempt["failed_at"] is not None


async def test_password_reset_before_login_rejects_the_old_password(
    app: FastAPI, data_engine: Engine
) -> None:
    user_id = create_user(data_engine)
    with data_engine.begin() as conn:
        conn.execute(
            text("UPDATE users SET password_hash = :hash WHERE id = :id"),
            {"hash": hash_password_sync("a brand new passphrase"), "id": user_id},
        )

    async with client_for(app) as client:
        response = await login(client)

    assert response.status_code == 401
    assert _actions(data_engine) == {"auth.login_failed": 1}


async def test_deactivation_while_login_waits_rejects_the_login(
    app: FastAPI, data_engine: Engine
) -> None:
    user_id = create_user(data_engine)

    async with client_for(app) as client:
        with holding_user_row(data_engine, user_id) as holder:
            request = asyncio.create_task(login(client))
            await wait_for_lock_waiters(data_engine, 1, USER_ROW_LOCK)

            def deactivate() -> None:
                holder.execute(
                    text("UPDATE users SET is_active = false WHERE id = :id"), {"id": user_id}
                )
                holder.commit()

            await asyncio.to_thread(deactivate)
            response = await request

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"
    assert _actions(data_engine) == {"auth.login_failed": 1}


async def test_an_unchanged_row_lock_holder_does_not_change_the_outcome(
    app: FastAPI, data_engine: Engine
) -> None:
    user_id = create_user(data_engine)

    async with client_for(app) as client:
        with holding_user_row(data_engine, user_id) as holder:
            request = asyncio.create_task(login(client))
            await wait_for_lock_waiters(data_engine, 1, USER_ROW_LOCK)
            await asyncio.to_thread(holder.rollback)
            response = await request

    assert response.status_code == 200
    assert _actions(data_engine) == {"auth.login_succeeded": 1}


# --- Lock timeouts ----------------------------------------------------------------------------


async def test_user_row_lock_timeout_is_a_503_that_changes_nothing(
    make_settings: Callable[..., Settings],
    data_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.core.locks.LOCK_TIMEOUT", "200ms")
    app = create_app(make_settings())
    user_id = create_user(data_engine, password_hash=OUTDATED_HASHER.hash(PASSWORD))
    original_hash = password_hash_of(data_engine, user_id)
    try:
        async with client_for(app) as client:
            with holding_user_row(data_engine, user_id):
                response = await login(client)
    finally:
        await app.state.database.dispose()

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
    assert response.headers["Retry-After"] == "1"
    # Nothing changed: no upgrade, no audit. The reservation stays counted (ADR 0006).
    assert password_hash_of(data_engine, user_id) == original_hash
    assert audit_rows(data_engine) == []
    [attempt] = attempt_rows(data_engine)
    assert attempt["failed_at"] is None


async def test_attempt_lock_timeout_is_a_503_that_reserves_nothing(
    make_settings: Callable[..., Settings],
    data_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.core.locks.LOCK_TIMEOUT", "200ms")
    app = create_app(make_settings())
    create_user(data_engine)
    try:
        async with client_for(app) as client:
            with holding_attempt_lock(data_engine):
                response = await login(client)
    finally:
        await app.state.database.dispose()

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "1"
    assert attempt_rows(data_engine) == []
    assert audit_rows(data_engine) == []


async def test_lock_timeout_while_recording_a_failure_is_a_503(
    make_settings: Callable[..., Settings],
    data_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Recording a failure normally waits on no lock at all (its audit row has no actor, so
    # no foreign-key check). To prove a real PostgreSQL lock timeout there still becomes a
    # 503, the step first takes an advisory lock that this test holds.
    monkeypatch.setattr("app.core.locks.LOCK_TIMEOUT", "200ms")
    original = login_attempts.record_failure

    async def record_failure_behind_a_lock(
        session: AsyncSession, *args: object, **kwargs: object
    ) -> None:
        async with session.begin():
            await set_lock_timeout(session)
            await session.execute(text("SELECT pg_advisory_xact_lock(99, 1)"))
        await original(session, *args, **kwargs)

    monkeypatch.setattr(login_attempts, "record_failure", record_failure_behind_a_lock)
    app = create_app(make_settings())
    create_user(data_engine)
    conn = data_engine.connect()
    try:
        conn.execute(text("SELECT pg_advisory_lock(99, 1)"))
        async with client_for(app) as client:
            response = await login(client, password=WRONG_PASSWORD)
    finally:
        conn.execute(text("SELECT pg_advisory_unlock_all()"))
        conn.close()
        await app.state.database.dispose()

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
    # Nothing recorded; the reservation stays counted as in progress.
    assert audit_rows(data_engine) == []
    [attempt] = attempt_rows(data_engine)
    assert attempt["failed_at"] is None
