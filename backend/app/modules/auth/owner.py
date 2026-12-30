"""The owner re-check every owner-only change runs first (docs/adr/0006 "User management",
"Lock strategy"; Phase 2 specification 5.4 and 5.5).

Request authentication (``get_current_user``) happens before a change starts, so an owner can be
demoted or deactivated in between. Each owner-only change therefore begins its transaction with
``lock_and_recheck_owner``:

1. ``SET LOCAL lock_timeout`` (5 s);
2. the **owner lock**, advisory lock ``(1, 0)``: **shared** for ordinary owner-only changes
   (catalogue edits, creating staff, name edits, password resets), **exclusive** for anything
   that could change who is an active owner (role or status changes, creating an owner);
3. the caller's ``role`` and ``is_active``, read **fresh** after the lock, as a separate
   statement, so under READ COMMITTED it sees everything committed before the lock was granted.

The lock is held until the caller's transaction ends, so owner rights cannot be removed
halfway through the change. Removing them needs the lock exclusively.

Rules for callers:

* Call it **first** in the transaction, before any row lock: the owner lock is lock 1 in
  ADR 0006's order.
* Decide shared or exclusive **once**, from the request, before anything is read. Upgrading
  from shared to exclusive in one transaction could deadlock two transactions doing the
  same; this function refuses it.
* Do slow work (Argon2 hashing) **before** the transaction, never while the lock is held.
"""

import uuid

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ServiceUnavailableError
from app.core.locks import (
    OWNER_LOCK_CLASS,
    OWNER_LOCK_KEY,
    is_lock_timeout,
    set_lock_timeout,
    take_owner_lock,
)
from app.modules.auth.errors import ForbiddenError, UnauthorizedError
from app.modules.auth.models import User, UserRole

# PostgreSQL's names for the two advisory lock modes in pg_locks.
_SHARED = "ShareLock"
_EXCLUSIVE = "ExclusiveLock"

# The owner lock as this transaction already holds it, if at all. A two-key advisory lock
# appears with classid = key 1, objid = key 2 and objsubid = 2.
_HELD_OWNER_LOCK_MODES = text(
    "SELECT mode FROM pg_locks "
    "WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND granted "
    "AND database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
    "AND classid = :lock_class AND objid = :lock_key AND objsubid = 2"
)


class OwnerLockUpgradeError(RuntimeError):
    """A programming error: the transaction holds the owner lock shared and asked for it
    exclusively. Decide the mode once, before taking the lock."""


async def lock_and_recheck_owner(
    session: AsyncSession, actor_id: uuid.UUID, *, exclusive: bool = False
) -> None:
    """Take the owner lock and confirm the caller is still an active owner.

    Must run inside the caller's open transaction (``async with session.begin():``), as its
    first statement. Returns only if the caller is an active ``OWNER``; the lock is then held
    until that transaction commits or rolls back.

    Raises:
        UnauthorizedError: the caller no longer exists or is inactive (401, as on any
            protected request, ADR 0006 A8).
        ForbiddenError: the caller is active but no longer an ``OWNER`` (403).
        ServiceUnavailableError: the lock was not obtained within the lock timeout (503,
            nothing changed, ``Retry-After`` set).
        OwnerLockUpgradeError: the transaction already holds the lock shared and asked for
            it exclusively (a bug in the caller, so a 500).
    """
    if not session.in_transaction():
        raise RuntimeError("lock_and_recheck_owner must run inside an open transaction")
    try:
        await set_lock_timeout(session)
        held = set(
            (
                await session.execute(
                    _HELD_OWNER_LOCK_MODES,
                    {"lock_class": OWNER_LOCK_CLASS, "lock_key": OWNER_LOCK_KEY},
                )
            ).scalars()
        )
        if exclusive and _SHARED in held and _EXCLUSIVE not in held:
            raise OwnerLockUpgradeError(
                "The owner lock is already held shared in this transaction; it cannot be "
                "upgraded to exclusive"
            )
        await take_owner_lock(session, exclusive=exclusive)
        # A separate statement after the lock: it sees every change committed before the
        # lock was granted, including a demotion that held the lock exclusively.
        caller = (
            await session.execute(select(User.role, User.is_active).where(User.id == actor_id))
        ).one_or_none()
    except DBAPIError as exc:
        if is_lock_timeout(exc):
            raise ServiceUnavailableError() from None
        raise

    if caller is None or not caller.is_active:
        raise UnauthorizedError()
    if caller.role != UserRole.OWNER:
        raise ForbiddenError()
