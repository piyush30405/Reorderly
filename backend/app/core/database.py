"""Database engine and session management (SQLAlchemy 2, async, psycopg 3)."""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings


class Database:
    """Owns the engine and session factory for one application instance.

    Creating the engine performs no I/O; connections are opened lazily on first use.
    """

    def __init__(self, settings: Settings) -> None:
        self.engine: AsyncEngine = create_async_engine(
            settings.sqlalchemy_database_url,
            echo=settings.database_echo,
            # Keep bound parameters (password hashes, emails, IPs) out of error messages
            # and therefore out of the logs.
            hide_parameters=True,
            # Pinned, not left to the server default: the owner re-check and other locked
            # re-reads must see rows committed while they waited (ADR 0006 "Lock strategy").
            isolation_level="READ COMMITTED",
            pool_size=settings.database_pool_size,
            pool_pre_ping=True,
            connect_args={"connect_timeout": settings.database_connect_timeout_seconds},
        )
        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self.engine, expire_on_commit=False, autoflush=False
        )

    async def dispose(self) -> None:
        await self.engine.dispose()


def get_database(request: Request) -> Database:
    return request.app.state.database


async def get_session(
    database: Annotated[Database, Depends(get_database)],
) -> AsyncIterator[AsyncSession]:
    """Request-scoped session. Services own commit/rollback; this only guarantees cleanup."""
    async with database.session_factory() as session:
        yield session


DatabaseDep = Annotated[Database, Depends(get_database)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
