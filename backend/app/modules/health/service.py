"""Readiness checks: database connectivity and migration state."""

import asyncio
import logging
import time
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.modules.health.schemas import (
    DatabaseCheck,
    MigrationCheck,
    ReadinessChecks,
    ReadinessResponse,
)

logger = logging.getLogger(__name__)


def _describe(exc: BaseException) -> str:
    """A client-safe error description: the exception type only, never the message.

    Driver messages can contain host names, user names or connection strings.
    """
    if isinstance(exc, DBAPIError) and exc.orig is not None:
        return type(exc.orig).__name__
    return type(exc).__name__


async def _probe(engine: AsyncEngine) -> tuple[float, list[str]]:
    started = time.perf_counter()
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        has_version_table = (
            await conn.execute(text("SELECT to_regclass('public.alembic_version') IS NOT NULL"))
        ).scalar_one()
        if not has_version_table:
            return latency_ms, []
        rows = await conn.execute(text("SELECT version_num FROM alembic_version"))
        return latency_ms, sorted(row[0] for row in rows)


async def check_readiness(
    engine: AsyncEngine, expected_heads: tuple[str, ...], timeout_seconds: float
) -> ReadinessResponse:
    expected = list(expected_heads)
    try:
        latency_ms, current = await asyncio.wait_for(_probe(engine), timeout=timeout_seconds)
    except (TimeoutError, SQLAlchemyError, OSError) as exc:
        logger.warning("Readiness check: database unavailable (%s)", _describe(exc))
        database = DatabaseCheck(status="error", error=_describe(exc))
        migrations = MigrationCheck(
            status="error", current=[], expected=expected, error="database unavailable"
        )
    else:
        database = DatabaseCheck(status="ok", latency_ms=latency_ms)
        if current == expected:
            migrations = MigrationCheck(status="ok", current=current, expected=expected)
        else:
            migrations = MigrationCheck(
                status="error",
                current=current,
                expected=expected,
                error="database schema is not at the expected migration head",
            )

    ready = database.status == "ok" and migrations.status == "ok"
    return ReadinessResponse(
        status="ready" if ready else "not_ready",
        checks=ReadinessChecks(database=database, migrations=migrations),
        timestamp=datetime.now(UTC),
    )
