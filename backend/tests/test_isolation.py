"""Guards for test isolation (Phase 2 specification, section 11)."""

import pytest
from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.pool import NullPool

from app.modules.auth.models import User, UserRole
from tests import conftest
from tests.conftest import run_alembic


def test_refuses_to_run_under_xdist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")

    with pytest.raises(pytest.exit.Exception, match="xdist"):
        conftest.pytest_configure(None)  # type: ignore[arg-type]


# The next two tests run in file order: the first commits a row, the second must not see it.


async def test_isolation_first_test_commits_a_user(db_session: AsyncSession) -> None:
    db_session.add(
        User(
            full_name="Left Behind",
            email="left@example.com",
            password_hash="not-a-real-hash",
            role=UserRole.OWNER,
        )
    )
    await db_session.commit()

    assert await db_session.scalar(select(func.count()).select_from(User)) == 1


async def test_isolation_next_test_sees_no_users(db_session: AsyncSession) -> None:
    assert await db_session.scalar(select(func.count()).select_from(User)) == 0


def test_reset_refuses_a_database_not_named_test(test_database_url: URL) -> None:
    engine = create_engine(test_database_url.set(database="postgres"), poolclass=NullPool)
    try:
        with pytest.raises(RuntimeError, match="must end in '_test'"):
            conftest.reset_data_tables(engine)
    finally:
        engine.dispose()


def test_reset_refuses_a_schema_that_is_not_at_head(migrations_database_url: URL) -> None:
    engine: Engine = create_engine(migrations_database_url, poolclass=NullPool)
    try:
        run_alembic(migrations_database_url, "downgrade", "0001")
        with pytest.raises(RuntimeError, match="not at head"):
            conftest.reset_data_tables(engine)
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")
        engine.dispose()
