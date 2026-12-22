"""Migration history integrity, checked against real PostgreSQL."""

import asyncio
from collections.abc import Iterator

import pytest
from alembic.util import CommandError
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.migrations import expected_head_revisions
from tests.conftest import run_alembic


@pytest.fixture
def sync_engine(migrations_database_url: URL) -> Iterator[Engine]:
    engine = create_engine(migrations_database_url)
    try:
        yield engine
    finally:
        engine.dispose()


def _current_revisions(engine: Engine) -> list[str]:
    with engine.connect() as conn:
        exists = conn.execute(
            text("SELECT to_regclass('public.alembic_version') IS NOT NULL")
        ).scalar_one()
        if not exists:
            return []
        rows = conn.execute(text("SELECT version_num FROM alembic_version"))
        return sorted(row[0] for row in rows)


def test_migration_history_has_a_single_head() -> None:
    assert len(expected_head_revisions()) == 1


def test_upgrade_and_downgrade_round_trip(
    migrations_database_url: URL, sync_engine: Engine
) -> None:
    try:
        run_alembic(migrations_database_url, "downgrade", "base")
        assert _current_revisions(sync_engine) == []

        run_alembic(migrations_database_url, "upgrade", "head")
        assert _current_revisions(sync_engine) == list(expected_head_revisions())
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")


async def test_migrations_run_when_called_from_a_running_event_loop(
    migrations_database_url: URL, sync_engine: Engine
) -> None:
    """Regression: env.py must not call asyncio.run() inside an already running loop.

    run_alembic is a synchronous helper, so an async test or fixture may call it while
    pytest-asyncio's loop is running in this thread.
    """
    asyncio.get_running_loop()  # precondition: this test body runs inside a live loop
    try:
        run_alembic(migrations_database_url, "downgrade", "base")
        assert _current_revisions(sync_engine) == []
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")
    assert _current_revisions(sync_engine) == list(expected_head_revisions())


def test_engine_is_disposed_when_a_migration_fails(
    migrations_database_url: URL, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: env.py must release its engine even when the migration raises."""
    disposed: list[AsyncEngine] = []
    original_dispose = AsyncEngine.dispose

    async def recording_dispose(self: AsyncEngine, close: bool = True) -> None:
        disposed.append(self)
        await original_dispose(self, close)

    monkeypatch.setattr(AsyncEngine, "dispose", recording_dispose)

    # An unknown target revision fails inside the migration run, after env.py has
    # created its engine and opened a connection.
    with pytest.raises(CommandError):
        run_alembic(migrations_database_url, "upgrade", "no_such_revision")

    assert len(disposed) == 1


def test_phase_one_schema_contains_no_business_tables(
    migrations_database_url: URL, sync_engine: Engine
) -> None:
    run_alembic(migrations_database_url, "upgrade", "head")
    # Phase 1 is foundation only: the only table should be Alembic's own bookkeeping.
    tables = set(inspect(sync_engine).get_table_names(schema="public"))
    assert tables == {"alembic_version"}


def test_schema_changes_never_touch_the_main_test_database(
    test_database_url: URL, migrations_database_url: URL
) -> None:
    assert migrations_database_url.database != test_database_url.database
    assert migrations_database_url.database.endswith("_migrations_test")
    main_engine = create_engine(test_database_url)
    try:
        run_alembic(migrations_database_url, "downgrade", "base")
        assert _current_revisions(main_engine) == list(expected_head_revisions())
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")
        main_engine.dispose()
