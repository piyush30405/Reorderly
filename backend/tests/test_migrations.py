"""Migration history integrity, checked against real PostgreSQL."""

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.engine import URL

from app.core.migrations import expected_head_revisions
from tests.conftest import run_alembic


@pytest.fixture
def sync_engine(test_database_url: URL) -> Iterator[Engine]:
    engine = create_engine(test_database_url)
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


def test_upgrade_and_downgrade_round_trip(test_database_url: URL, sync_engine: Engine) -> None:
    try:
        run_alembic(test_database_url, "downgrade", "base")
        assert _current_revisions(sync_engine) == []

        run_alembic(test_database_url, "upgrade", "head")
        assert _current_revisions(sync_engine) == list(expected_head_revisions())
    finally:
        run_alembic(test_database_url, "upgrade", "head")


def test_phase_one_schema_contains_no_business_tables(sync_engine: Engine) -> None:
    # Phase 1 is foundation only: the only table should be Alembic's own bookkeeping.
    tables = set(inspect(sync_engine).get_table_names(schema="public"))
    assert tables == {"alembic_version"}
