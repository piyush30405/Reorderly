"""PostgreSQL-backed login limit (docs/adr/0006 "Login rate limiting").

Each attempt is **reserved before** the password is checked, in its own short transaction
under an advisory lock for that email and IP (lock key ``(2, hashtext(email || '|' || ip))``).
Failed **and in-progress** attempts count, so at most ``LOGIN_MAX_FAILED_ATTEMPTS`` passwords
can be tested per window, however many requests arrive together.

- A wrong password marks its reservation failed.
- A correct password deletes its own reservation and that email-and-IP's *failed* attempts,
  inside the session transaction. Other in-progress reservations stay counted.
- An attempt interrupted between the two steps stays counted until the window passes.
- Rows older than the window are deleted as failures are recorded, skipping locked rows.
"""

import math
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.locks import set_lock_timeout
from app.modules.audit.service import AuditAction, record
from app.modules.auth.errors import LoginRateLimitedError
from app.modules.auth.models import User

# Lock class 2 of ADR 0006 (class 1 is the owner lock, from milestone M5).
LOGIN_ATTEMPT_LOCK_CLASS = 2

# Bounds the clean-up work done by any single failed login.
_EXPIRED_ROWS_PER_CLEANUP = 500

_WINDOW = "make_interval(secs => :window)"


def _key(email: str, ip: str) -> dict[str, Any]:
    return {"email": email, "ip": ip}


async def reserve(
    session: AsyncSession,
    settings: Settings,
    *,
    email: str,
    ip: str,
    audit_context: dict[str, Any],
) -> uuid.UUID:
    """Reserve an attempt, or record ``auth.login_rate_limited`` and raise 429.

    Runs and commits its own transaction; no password work happens while it is open.
    """
    window = settings.login_attempt_window_seconds
    limited_for: int | None = None
    async with session.begin():
        await set_lock_timeout(session)
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:lock_class, hashtext(:email || '|' || :ip))"),
            {"lock_class": LOGIN_ATTEMPT_LOCK_CLASS, **_key(email, ip)},
        )
        counted = (
            await session.execute(
                text(
                    "SELECT count(*) AS attempts, min(attempted_at) AS oldest, now() AS now "
                    "FROM login_attempts "
                    "WHERE email = :email AND ip_address = CAST(:ip AS inet) "
                    f"AND attempted_at > now() - {_WINDOW}"
                ),
                {**_key(email, ip), "window": window},
            )
        ).one()
        if counted.attempts >= settings.login_max_failed_attempts:
            # The oldest counted attempt leaves the window first, freeing a place.
            frees_at = counted.oldest + timedelta(seconds=window)
            limited_for = max(1, math.ceil((frees_at - counted.now).total_seconds()))
            user_id = await session.scalar(select(User.id).where(User.email == email))
            await record(
                session,
                action=AuditAction.AUTH_LOGIN_RATE_LIMITED,
                entity_type="user",
                entity_id=user_id,
                new_values=audit_context,
            )
            attempt_id = None
        else:
            attempt_id = await session.scalar(
                text(
                    "INSERT INTO login_attempts (email, ip_address) "
                    "VALUES (:email, CAST(:ip AS inet)) RETURNING id"
                ),
                _key(email, ip),
            )
    # Raised after the commit, so the rate-limit audit row is kept.
    if limited_for is not None:
        raise LoginRateLimitedError(limited_for)
    assert attempt_id is not None
    return attempt_id


async def record_failure(
    session: AsyncSession,
    settings: Settings,
    *,
    attempt_id: uuid.UUID,
    user_id: uuid.UUID | None,
    audit_context: dict[str, Any],
) -> None:
    """Mark the reservation failed and audit ``auth.login_failed``, in one transaction."""
    async with session.begin():
        await set_lock_timeout(session)
        await session.execute(
            text("UPDATE login_attempts SET failed_at = now() WHERE id = :id"),
            {"id": attempt_id},
        )
        await session.execute(
            text(
                "DELETE FROM login_attempts WHERE id IN ("
                "  SELECT id FROM login_attempts"
                f"  WHERE attempted_at <= now() - {_WINDOW}"
                "  LIMIT :batch FOR UPDATE SKIP LOCKED)"
            ),
            {"window": settings.login_attempt_window_seconds, "batch": _EXPIRED_ROWS_PER_CLEANUP},
        )
        # No actor and never the attempted email (owner decision Q3). The entity is the
        # account if one exists; an unknown email has none.
        await record(
            session,
            action=AuditAction.AUTH_LOGIN_FAILED,
            entity_type="user",
            entity_id=user_id,
            new_values=audit_context,
        )


async def clear_after_success(
    session: AsyncSession, *, attempt_id: uuid.UUID, email: str, ip: str
) -> None:
    """Inside the caller's session transaction: remove this reservation and the failures."""
    await session.execute(
        text(
            "DELETE FROM login_attempts WHERE id = :id OR ("
            "  email = :email AND ip_address = CAST(:ip AS inet) AND failed_at IS NOT NULL)"
        ),
        {"id": attempt_id, **_key(email, ip)},
    )
