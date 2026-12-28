"""Migration history integrity, checked against real PostgreSQL."""

import asyncio
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.util import CommandError
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncEngine

from alembic import command
from app.core.migrations import BACKEND_ROOT, alembic_config, expected_head_revisions
from tests.conftest import run_alembic

# Everything revision 0002 creates, apart from constraints (which live on the tables).
TABLES_0002 = {
    "users",
    "refresh_token_families",
    "refresh_tokens",
    "login_attempts",
    "audit_logs",
}
TYPES_0002 = {"user_role"}
INDEXES_0002 = {
    "pk_users",
    "pk_refresh_token_families",
    "pk_refresh_tokens",
    "pk_login_attempts",
    "pk_audit_logs",
    "uq_users_email",
    "uq_refresh_tokens_token_hash",
    "ix_refresh_token_families_user_id",
    "ix_refresh_tokens_family_id",
    "ix_login_attempts_email_ip_time",
    "ix_audit_logs_entity",
    "ix_audit_logs_user_time",
    "ix_audit_logs_created_at",
}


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


def test_exact_table_set_at_head(migrations_database_url: URL, sync_engine: Engine) -> None:
    run_alembic(migrations_database_url, "upgrade", "head")

    tables = set(inspect(sync_engine).get_table_names(schema="public"))

    assert tables == {"alembic_version"} | TABLES_0002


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


def _schema_objects(engine: Engine) -> tuple[set[str], set[str], set[str]]:
    """Tables, enum types and indexes in the public schema, ignoring Alembic's own."""
    with engine.connect() as conn:
        tables = set(inspect(conn).get_table_names(schema="public")) - {"alembic_version"}
        types = set(
            conn.execute(
                text(
                    "SELECT typname FROM pg_type "
                    "WHERE typtype = 'e' AND typnamespace = 'public'::regnamespace"
                )
            ).scalars()
        )
        indexes = set(
            conn.execute(
                text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
                )
            ).scalars()
        )
    return tables, types, indexes


NOTHING: tuple[set[str], set[str], set[str]] = (set(), set(), set())
EVERYTHING_0002 = (TABLES_0002, TYPES_0002, INDEXES_0002)


def test_upgrade_from_0001_to_0002(migrations_database_url: URL, sync_engine: Engine) -> None:
    try:
        run_alembic(migrations_database_url, "downgrade", "0001")
        assert _current_revisions(sync_engine) == ["0001"]
        assert _schema_objects(sync_engine) == NOTHING

        run_alembic(migrations_database_url, "upgrade", "0002")

        assert _current_revisions(sync_engine) == ["0002"]
        assert _schema_objects(sync_engine) == EVERYTHING_0002
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")


def _failing_migration_scripts(tmp_path: Path) -> Path:
    """A copy of the migration scripts in which 0002 fails after creating its objects."""
    scripts = tmp_path / "alembic"
    shutil.copytree(BACKEND_ROOT / "alembic", scripts, ignore=shutil.ignore_patterns("__pycache__"))
    [revision] = scripts.glob("versions/*_0002_*.py")
    source = revision.read_text(encoding="utf-8")
    marker = "\n\ndef downgrade()"
    assert source.count(marker) == 1
    failure = """
    created = op.get_bind().exec_driver_sql(
        "SELECT count(*) FROM pg_tables WHERE schemaname = 'public' "
        "AND tablename <> 'alembic_version'"
    ).scalar_one()
    raise RuntimeError(f"simulated failure after creating {created} tables")
"""
    revision.write_text(source.replace(marker, failure + marker), encoding="utf-8")
    return scripts


@pytest.mark.parametrize("start", ["empty database", "base", "0001"])
def test_failed_0002_leaves_the_database_at_0001_and_can_be_retried(
    start: str, migrations_database_url: URL, sync_engine: Engine, tmp_path: Path
) -> None:
    config = alembic_config(migrations_database_url)
    config.attributes["configure_logger"] = False
    config.set_main_option("script_location", str(_failing_migration_scripts(tmp_path)))
    try:
        run_alembic(migrations_database_url, "downgrade", "0001" if start == "0001" else "base")
        if start == "empty database":
            # As on a first install: not even Alembic's version table exists.
            with sync_engine.begin() as conn:
                conn.execute(text("DROP TABLE alembic_version"))

        with pytest.raises(RuntimeError, match="after creating 5 tables"):
            command.upgrade(config, "head")

        # 0001 committed on its own; all of 0002 was rolled back.
        assert _current_revisions(sync_engine) == ["0001"]
        assert _schema_objects(sync_engine) == NOTHING

        # The retry with the real scripts succeeds.
        run_alembic(migrations_database_url, "upgrade", "head")
        assert _current_revisions(sync_engine) == list(expected_head_revisions())
        assert _schema_objects(sync_engine) == EVERYTHING_0002
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")


def test_downgrade_from_0002_removes_every_object(
    migrations_database_url: URL, sync_engine: Engine
) -> None:
    try:
        run_alembic(migrations_database_url, "upgrade", "0002")
        assert _schema_objects(sync_engine) == EVERYTHING_0002

        run_alembic(migrations_database_url, "downgrade", "0001")

        assert _current_revisions(sync_engine) == ["0001"]
        assert _schema_objects(sync_engine) == NOTHING
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")
    assert _current_revisions(sync_engine) == list(expected_head_revisions())
