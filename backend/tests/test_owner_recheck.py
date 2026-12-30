"""The owner re-check (``lock_and_recheck_owner``; ADR 0006 "User management", "Lock strategy";
Phase 2 specification 5.4, 5.5), on real PostgreSQL.

Races are forced, never timed: a separate connection holds the owner lock, the test waits until
PostgreSQL shows the re-check blocked on it, and only then changes the caller and releases.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.errors import ServiceUnavailableError
from app.modules.auth.errors import ForbiddenError, UnauthorizedError
from app.modules.auth.models import UserRole
from app.modules.auth.owner import OwnerLockUpgradeError, lock_and_recheck_owner
from tests.auth_support import wait_for_lock_waiters
from tests.catalogue_support import (
    create_actor,
    holding_owner_lock,
    owner_lock_holders,
    owner_lock_is_free,
    set_user,
)

SHARED_WAIT = "pg_advisory_xact_lock_shared"
EXCLUSIVE_WAIT = "pg_advisory_xact_lock("


@pytest.fixture(autouse=True)
def _long_lock_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    # Longer than any wait in these tests; the timeout test shortens it again.
    monkeypatch.setattr("app.core.locks.LOCK_TIMEOUT", "30s")


@pytest.fixture
async def other_session(test_database_url: URL) -> AsyncIterator[AsyncSession]:
    """A second session, for a re-check running alongside the test's own."""
    engine = create_async_engine(test_database_url, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False, autoflush=False) as session:
            yield session
    finally:
        await engine.dispose()


async def _recheck(session: AsyncSession, actor_id: uuid.UUID, *, exclusive: bool = False) -> None:
    """One complete owner-only transaction that does nothing but the re-check."""
    async with session.begin():
        await lock_and_recheck_owner(session, actor_id, exclusive=exclusive)


# --- Who may continue ----------------------------------------------------------------------------


async def test_an_active_owner_continues(db_session: AsyncSession, data_engine: Engine) -> None:
    owner = create_actor(data_engine)

    await _recheck(db_session, owner)  # no exception


@pytest.mark.parametrize(
    ("role", "is_active", "error"),
    [
        (UserRole.INVENTORY_STAFF, True, ForbiddenError),  # demoted, or never an owner
        (UserRole.OWNER, False, UnauthorizedError),  # deactivated owner
        (UserRole.INVENTORY_STAFF, False, UnauthorizedError),  # inactive wins over role
    ],
    ids=["active-staff-403", "inactive-owner-401", "inactive-staff-401"],
)
async def test_a_caller_who_is_not_an_active_owner_is_refused(
    db_session: AsyncSession,
    data_engine: Engine,
    role: UserRole,
    is_active: bool,
    error: type[Exception],
) -> None:
    caller = create_actor(data_engine, role=role, is_active=is_active)

    with pytest.raises(error) as caught:
        await _recheck(db_session, caller)

    expected_status = 403 if error is ForbiddenError else 401
    assert caught.value.status_code == expected_status


async def test_a_caller_who_no_longer_exists_is_401(db_session: AsyncSession) -> None:
    with pytest.raises(UnauthorizedError):
        await _recheck(db_session, uuid.uuid4())


# --- The lock: modes, lifetime, no row lock ------------------------------------------------------


@pytest.mark.parametrize(("exclusive", "mode"), [(False, "ShareLock"), (True, "ExclusiveLock")])
async def test_the_lock_is_held_in_the_requested_mode_until_the_transaction_ends(
    db_session: AsyncSession, data_engine: Engine, exclusive: bool, mode: str
) -> None:
    owner = create_actor(data_engine)

    async with db_session.begin():
        await lock_and_recheck_owner(db_session, owner, exclusive=exclusive)
        assert [held_mode for _, held_mode in owner_lock_holders(data_engine)] == [mode]

    assert owner_lock_holders(data_engine) == []
    assert owner_lock_is_free(data_engine)


def test_an_owner_lock_in_another_database_is_not_counted(
    data_engine: Engine, migrations_database_url: URL
) -> None:
    # Advisory locks are per database, but pg_locks lists the whole server: the helpers must
    # not count, for example, a create-owner run against the development database.
    other = create_engine(migrations_database_url, poolclass=NullPool)
    try:
        with holding_owner_lock(other, exclusive=True):
            assert [mode for _, mode in owner_lock_holders(other)] == ["ExclusiveLock"]
            assert owner_lock_holders(data_engine) == []
            assert owner_lock_is_free(data_engine)
    finally:
        other.dispose()


@pytest.mark.parametrize("error", [ForbiddenError, UnauthorizedError])
async def test_a_refused_caller_leaves_no_lock_behind(
    db_session: AsyncSession, data_engine: Engine, error: type[Exception]
) -> None:
    caller = (
        create_actor(data_engine, role=UserRole.INVENTORY_STAFF)
        if error is ForbiddenError
        else create_actor(data_engine, is_active=False)
    )

    with pytest.raises(error):
        await _recheck(db_session, caller)

    assert owner_lock_is_free(data_engine)


async def test_the_recheck_takes_no_row_lock_on_users(
    db_session: AsyncSession, data_engine: Engine
) -> None:
    # ADR 0006: role and status change only under the exclusive owner lock, so the caller's own
    # row needs no lock, and the re-check must not take one.
    owner = create_actor(data_engine)

    async with db_session.begin():
        await lock_and_recheck_owner(db_session, owner)
        with data_engine.begin() as other:
            other.execute(text("SET LOCAL lock_timeout = '1s'"))
            locked = other.execute(
                text("SELECT id FROM users WHERE id = :id FOR UPDATE NOWAIT"), {"id": owner}
            ).scalar_one()
    assert locked == owner


async def test_shared_rechecks_run_side_by_side(
    db_session: AsyncSession, other_session: AsyncSession, data_engine: Engine
) -> None:
    first, second = create_actor(data_engine), create_actor(data_engine)

    async with db_session.begin():
        await lock_and_recheck_owner(db_session, first)
        # A second shared holder is granted at once while the first still holds the lock.
        await asyncio.wait_for(_recheck(other_session, second), timeout=5)


async def test_an_exclusive_recheck_waits_for_shared_holders(
    db_session: AsyncSession, data_engine: Engine
) -> None:
    owner = create_actor(data_engine)

    with holding_owner_lock(data_engine, exclusive=False):
        task = asyncio.create_task(_recheck(db_session, owner, exclusive=True))
        await wait_for_lock_waiters(data_engine, 1, EXCLUSIVE_WAIT)
        assert not task.done()
    await asyncio.wait_for(task, timeout=10)  # released: it continues


# --- The re-check reads after the lock (C15-style races) -----------------------------------------


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"role": UserRole.INVENTORY_STAFF}, ForbiddenError),
        ({"is_active": False}, UnauthorizedError),
    ],
    ids=["demoted-while-waiting-403", "deactivated-while-waiting-401"],
)
async def test_a_change_committed_while_the_recheck_waits_is_seen(
    db_session: AsyncSession, data_engine: Engine, change: dict, error: type[Exception]
) -> None:
    owner = create_actor(data_engine)

    with holding_owner_lock(data_engine, exclusive=True) as holder:
        task = asyncio.create_task(_recheck(db_session, owner))
        await wait_for_lock_waiters(data_engine, 1, SHARED_WAIT)
        set_user(holder, owner, **change)
        holder.commit()  # the demotion commits and releases the lock

    with pytest.raises(error):
        await asyncio.wait_for(task, timeout=10)


async def test_a_change_rolled_back_while_the_recheck_waits_is_not_seen(
    db_session: AsyncSession, data_engine: Engine
) -> None:
    owner = create_actor(data_engine)

    with holding_owner_lock(data_engine, exclusive=True) as holder:
        task = asyncio.create_task(_recheck(db_session, owner))
        await wait_for_lock_waiters(data_engine, 1, SHARED_WAIT)
        set_user(holder, owner, role=UserRole.INVENTORY_STAFF)
        # leaving the block rolls the demotion back

    await asyncio.wait_for(task, timeout=10)  # still an owner: continues


# --- Lock timeout ---------------------------------------------------------------------------------


async def test_a_lock_timeout_is_a_503_that_leaves_nothing_held(
    db_session: AsyncSession, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.core.locks.LOCK_TIMEOUT", "200ms")
    owner = create_actor(data_engine)

    with holding_owner_lock(data_engine, exclusive=True):
        with pytest.raises(ServiceUnavailableError) as caught:
            await _recheck(db_session, owner)
        holders = owner_lock_holders(data_engine)

    assert caught.value.status_code == 503
    assert caught.value.headers == {"Retry-After": "1"}
    assert [mode for _, mode in holders] == ["ExclusiveLock"]  # only the other connection
    assert not db_session.in_transaction()
    assert owner_lock_is_free(data_engine)


# --- Misuse is refused ----------------------------------------------------------------------------


async def test_a_shared_lock_is_never_upgraded_to_exclusive(
    db_session: AsyncSession, data_engine: Engine
) -> None:
    owner = create_actor(data_engine)

    with pytest.raises(OwnerLockUpgradeError):
        async with db_session.begin():
            await lock_and_recheck_owner(db_session, owner)
            await lock_and_recheck_owner(db_session, owner, exclusive=True)

    assert owner_lock_is_free(data_engine)


@pytest.mark.parametrize(
    ("first", "second"),
    [(False, False), (True, True), (True, False)],
    ids=["shared-twice", "exclusive-twice", "exclusive-then-shared"],
)
async def test_repeating_the_recheck_without_upgrading_is_allowed(
    db_session: AsyncSession, data_engine: Engine, first: bool, second: bool
) -> None:
    owner = create_actor(data_engine)

    async with db_session.begin():
        await lock_and_recheck_owner(db_session, owner, exclusive=first)
        await lock_and_recheck_owner(db_session, owner, exclusive=second)

    assert owner_lock_is_free(data_engine)


async def test_the_recheck_refuses_to_run_outside_a_transaction(
    db_session: AsyncSession, data_engine: Engine
) -> None:
    owner = create_actor(data_engine)

    with pytest.raises(RuntimeError, match="inside an open transaction"):
        await lock_and_recheck_owner(db_session, owner)

    assert owner_lock_is_free(data_engine)
