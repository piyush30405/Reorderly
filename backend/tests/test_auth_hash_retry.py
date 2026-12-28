"""Changed password hashes during login: Argon2 only outside transactions and row locks.

When the stored hash changes between verification and the locked confirmation, login ends
its transaction (releasing the lock), verifies the new hash with no transaction open, and
locks again, for at most ``MAX_LOCK_ROUNDS`` rounds.

A wrapper around the service's Argon2 calls (1) checks, from a separate connection, that no
transaction is open anywhere in the database and that the user row can be locked at once,
and (2) makes the "concurrent" hash changes happen exactly between rounds.
"""

import asyncio
import functools
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, text

from app.core.config import Settings
from app.core.security import hash_password_sync
from app.main import create_app
from app.modules.auth import service
from tests.auth_support import (
    OUTDATED_HASHER,
    PASSWORD,
    WRONG_PASSWORD,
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


def _set(engine: Engine, user_id: uuid.UUID, **values: Any) -> None:
    columns = ", ".join(f"{name} = :{name}" for name in values)
    with engine.begin() as conn:
        conn.execute(text(f"UPDATE users SET {columns} WHERE id = :id"), {**values, "id": user_id})


def _database_state(engine: Engine, user_id: uuid.UUID | None) -> dict[str, Any]:
    """What a separate connection sees while an Argon2 operation is running."""
    with engine.connect() as conn:
        # Every other client connection to this database that is inside a transaction, by
        # its query. (Autovacuum workers also show a transaction; they are not clients.)
        open_transactions = list(
            conn.execute(
                text(
                    "SELECT backend_type || ' ' || state || ': ' || left(query, 120) "
                    "FROM pg_stat_activity "
                    "WHERE datname = current_database() AND xact_start IS NOT NULL "
                    "AND backend_type = 'client backend' AND pid <> pg_backend_pid()"
                )
            ).scalars()
        )
        conn.rollback()  # end the implicit transaction before starting the probe's own
        row_free = True
        if user_id is not None:
            transaction = conn.begin()
            try:
                conn.execute(
                    text("SELECT 1 FROM users WHERE id = :id FOR NO KEY UPDATE NOWAIT"),
                    {"id": user_id},
                )
            except Exception:  # LockNotAvailable: someone holds the row
                row_free = False
            finally:
                transaction.rollback()
    return {"open_transactions": open_transactions, "row_free": row_free}


class Argon2Probe:
    """Wraps the service's Argon2 calls: observes the database, then runs a side effect."""

    def __init__(self, engine: Engine, user_id: uuid.UUID | None) -> None:
        self.engine = engine
        self.user_id = user_id
        self.observations: list[tuple[str, dict[str, Any]]] = []
        self.verified_hashes: list[str] = []
        self.side_effects: list[Callable[[], None]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in ("verify_password", "hash_password", "verify_dummy_password"):
            monkeypatch.setattr(service, name, self._wrap(name, getattr(service, name)))

    def _wrap(self, name: str, real: Callable[..., Awaitable[Any]]) -> Callable[..., Any]:
        async def probed(*args: Any) -> Any:
            state = await asyncio.to_thread(_database_state, self.engine, self.user_id)
            self.observations.append((name, state))
            if name == "verify_password":
                self.verified_hashes.append(args[0])
                if self.side_effects:
                    await asyncio.to_thread(self.side_effects.pop(0))
            return await real(*args)

        return probed

    def assert_never_inside_a_transaction(self) -> None:
        assert self.observations, "no Argon2 operation was observed"
        for name, state in self.observations:
            assert state == {"open_transactions": [], "row_free": True}, (name, state)


def _actions(engine: Engine) -> list[str]:
    return [row["action"] for row in audit_rows(engine)]


# --- Argon2 placement ---------------------------------------------------------------------------


async def test_argon2_never_runs_inside_a_transaction_or_under_the_row_lock(
    app: FastAPI, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = create_user(data_engine, password_hash=OUTDATED_HASHER.hash(PASSWORD))
    probe = Argon2Probe(data_engine, user_id)
    # During the first verification another correct login "upgrades" the hash, so this
    # login takes the retry path too: lock, see the change, release, verify, lock again.
    upgraded_elsewhere = hash_password_sync(PASSWORD)
    probe.side_effects.append(lambda: _set(data_engine, user_id, password_hash=upgraded_elsewhere))
    probe.install(monkeypatch)

    async with client_for(app) as client:
        assert (await login(client)).status_code == 200  # retry path
        assert (await login(client, password=WRONG_PASSWORD)).status_code == 401
        assert (await login(client, email="nobody@example.com")).status_code == 401  # dummy

    names = [name for name, _ in probe.observations]
    assert names.count("verify_password") == 3  # H1, the changed hash, the wrong password
    assert "hash_password" in names  # the upgrade of the outdated H1
    assert "verify_dummy_password" in names
    assert probe.verified_hashes[1] == upgraded_elsewhere
    probe.assert_never_inside_a_transaction()


# --- Retries ------------------------------------------------------------------------------------


async def test_two_consecutive_hash_changes_are_verified_and_login_succeeds(
    app: FastAPI, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = create_user(data_engine)
    second, third = hash_password_sync(PASSWORD), hash_password_sync(PASSWORD)
    probe = Argon2Probe(data_engine, user_id)
    probe.side_effects += [
        lambda: _set(data_engine, user_id, password_hash=second),
        lambda: _set(data_engine, user_id, password_hash=third),
    ]
    probe.install(monkeypatch)

    async with client_for(app) as client:
        response = await login(client)

    assert response.status_code == 200
    assert probe.verified_hashes[1:] == [second, third]  # each change verified, unlocked
    assert password_hash_of(data_engine, user_id) == third
    assert _actions(data_engine) == ["auth.login_succeeded"]
    assert attempt_rows(data_engine) == []
    probe.assert_never_inside_a_transaction()


async def test_a_hash_that_keeps_changing_exhausts_the_retries_without_a_session(
    app: FastAPI, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = create_user(data_engine)
    probe = Argon2Probe(data_engine, user_id)
    fresh_hashes = [hash_password_sync(PASSWORD) for _ in range(service.MAX_LOCK_ROUNDS)]
    probe.side_effects += [
        functools.partial(_set, data_engine, user_id, password_hash=value) for value in fresh_hashes
    ]
    probe.install(monkeypatch)

    async with client_for(app) as client:
        response = await login(client)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
    assert "access_token" not in response.text
    # One verification before the first round, one after each round but the last.
    assert len(probe.verified_hashes) == service.MAX_LOCK_ROUNDS
    # Nothing committed: no success, no failure; the reservation stays counted.
    assert audit_rows(data_engine) == []
    [attempt] = attempt_rows(data_engine)
    assert attempt["failed_at"] is None
    probe.assert_never_inside_a_transaction()


async def test_deactivation_during_the_retry_fails_without_a_session(
    app: FastAPI, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = create_user(data_engine)
    probe = Argon2Probe(data_engine, user_id)
    probe.side_effects += [
        lambda: _set(data_engine, user_id, password_hash=hash_password_sync(PASSWORD)),
        lambda: _set(data_engine, user_id, is_active=False),  # while re-verifying
    ]
    probe.install(monkeypatch)

    async with client_for(app) as client:
        response = await login(client)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"
    assert _actions(data_engine) == ["auth.login_failed"]
    [attempt] = attempt_rows(data_engine)
    assert attempt["failed_at"] is not None
    probe.assert_never_inside_a_transaction()


async def test_a_password_reset_during_the_retry_rejects_the_old_password(
    app: FastAPI, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = create_user(data_engine)
    reset_hash = hash_password_sync("a brand new passphrase")
    probe = Argon2Probe(data_engine, user_id)
    probe.side_effects += [
        lambda: _set(data_engine, user_id, password_hash=hash_password_sync(PASSWORD)),
        lambda: _set(data_engine, user_id, password_hash=reset_hash),  # while re-verifying
    ]
    probe.install(monkeypatch)

    async with client_for(app) as client:
        response = await login(client)

    # Round 2 sees the reset hash; the old password fails against it, outside the lock.
    assert response.status_code == 401
    assert probe.verified_hashes[-1] == reset_hash
    assert password_hash_of(data_engine, user_id) == reset_hash
    assert _actions(data_engine) == ["auth.login_failed"]
    probe.assert_never_inside_a_transaction()
