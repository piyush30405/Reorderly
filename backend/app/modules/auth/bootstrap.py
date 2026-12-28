"""Creating the first owner (docs/adr/0006 "Owner bootstrap and first login", decision A10).

Used by the ``create-owner`` command (``app.modules.auth.cli``). It never modifies an existing
account: it creates an active ``OWNER`` only when no active owner exists and the email is not
used by any account, staff or owner, active or not.

Two steps, so the slow password hashing never runs inside a transaction:

1. ``precheck``: a short read-only transaction, before the operator is asked for a password,
   so a repeated run exits without a prompt.
2. ``create_first_owner``: one transaction holding the **owner lock exclusively** that
   re-checks both conditions and only then inserts the user and its audit row. Concurrent
   runs queue on the lock, so two of them can never both create an owner, whatever emails
   they use.
"""

import uuid
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.locks import set_lock_timeout, take_owner_lock
from app.modules.audit.service import AuditAction, record
from app.modules.auth.models import User, UserRole


class BootstrapOutcome(StrEnum):
    CREATED = "created"
    ACTIVE_OWNER_EXISTS = "active_owner_exists"
    EMAIL_IN_USE = "email_in_use"


@dataclass(frozen=True)
class BootstrapResult:
    outcome: BootstrapOutcome
    user_id: uuid.UUID | None = None


async def _blocking_condition(session: AsyncSession, email: str) -> BootstrapOutcome | None:
    """Why no owner may be created now, or None. An active owner is checked first: it always
    means "nothing to do", even when that owner has the given email."""
    active_owner = await session.scalar(
        select(exists().where(User.role == UserRole.OWNER, User.is_active.is_(True)))
    )
    if active_owner:
        return BootstrapOutcome.ACTIVE_OWNER_EXISTS
    email_in_use = await session.scalar(select(exists().where(User.email == email)))
    if email_in_use:
        return BootstrapOutcome.EMAIL_IN_USE
    return None


async def precheck(session: AsyncSession, *, email: str) -> BootstrapOutcome | None:
    """Read-only, in its own short transaction. ``email`` must already be normalised."""
    async with session.begin():
        return await _blocking_condition(session, email)


async def create_first_owner(
    session: AsyncSession, *, email: str, full_name: str, password_hash: str
) -> BootstrapResult:
    """Create the first owner, unless the conditions no longer hold under the owner lock.

    ``email`` must be normalised, ``full_name`` validated and ``password_hash`` an Argon2id
    hash computed beforehand (never inside this transaction). Raises the database error on
    a lock timeout (``app.core.locks.is_lock_timeout``) or a uniqueness conflict; in every
    such case the transaction is rolled back and nothing is created.
    """
    async with session.begin():
        await set_lock_timeout(session)
        await take_owner_lock(session, exclusive=True)
        blocked = await _blocking_condition(session, email)
        if blocked is not None:
            return BootstrapResult(blocked)
        owner = User(
            full_name=full_name,
            email=email,
            password_hash=password_hash,
            role=UserRole.OWNER,
            is_active=True,
        )
        session.add(owner)
        await session.flush()
        # No actor: nobody is signed in. Only allowlisted fields; never the password or hash.
        await record(
            session,
            action=AuditAction.AUTH_OWNER_BOOTSTRAPPED,
            entity_type="user",
            entity_id=owner.id,
            new_values={
                "full_name": full_name,
                "email": email,
                "role": UserRole.OWNER,
                "is_active": True,
                "via": "cli",
            },
        )
    return BootstrapResult(BootstrapOutcome.CREATED, owner.id)
