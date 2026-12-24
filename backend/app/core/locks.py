"""Lock timeouts for transactions that take row or advisory locks (docs/adr/0006 "Lock strategy").

Every such transaction sets ``lock_timeout`` first. A lock not obtained in time raises
PostgreSQL error 55P03 (``lock_not_available``); the transaction is rolled back, nothing is
changed, and the API answers 503 ``service_unavailable`` with ``Retry-After``.
"""

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

# ADR 0006: 5 seconds. Read at call time, so tests can shorten it.
LOCK_TIMEOUT = "5s"

LOCK_NOT_AVAILABLE = "55P03"


async def set_lock_timeout(session: AsyncSession) -> None:
    """Apply the lock timeout to the current transaction only (``SET LOCAL``)."""
    # SET does not accept bind parameters; the value is a module constant, never input.
    await session.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))


def is_lock_timeout(exc: BaseException) -> bool:
    """True when ``exc`` is PostgreSQL's "lock not available" error."""
    if not isinstance(exc, DBAPIError):
        return False
    return getattr(exc.orig, "sqlstate", None) == LOCK_NOT_AVAILABLE
