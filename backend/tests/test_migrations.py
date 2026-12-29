"""Migration history integrity, checked against real PostgreSQL."""

import asyncio
import io
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.util import CommandError
from sqlalchemy import Connection, Engine, create_engine, inspect, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError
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
DOMAINS_0002: set[str] = set()

# Everything revision 0003 adds.
TABLES_0003 = {"product_categories", "products"}
DOMAINS_0003 = {"money_amount"}
INDEXES_0003 = {
    "pk_product_categories",
    "uq_product_categories_name_ci",
    "pk_products",
    "uq_products_sku",
    "ix_products_name",
    "ix_products_category_id",
    "ix_products_name_trgm",
    "ix_products_sku_trgm",
}

# The exact messages of Phase 2 specification 3.3.
PG_TRGM_UNAVAILABLE_MESSAGE = (
    "PostgreSQL extension pg_trgm is not available on this server. Install the contrib "
    "package (for example postgresql-contrib) or use an image that includes it, then re-run "
    "`alembic upgrade head`."
)
PG_TRGM_PRIVILEGE_MESSAGE = (
    "Could not create extension pg_trgm: the migration role needs CREATE privilege on the "
    "database (pg_trgm is a trusted extension since PostgreSQL 13)."
)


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

    assert tables == {"alembic_version"} | TABLES_0002 | TABLES_0003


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


SchemaObjects = tuple[set[str], set[str], set[str], set[str]]


def _types_of_kind(conn: Connection, kind: str) -> set[str]:
    return set(
        conn.execute(
            text(
                "SELECT typname FROM pg_type "
                "WHERE typtype = :kind AND typnamespace = 'public'::regnamespace"
            ),
            {"kind": kind},
        ).scalars()
    )


def _schema_objects(engine: Engine) -> SchemaObjects:
    """Tables, enum types, domains and indexes in the public schema, ignoring Alembic's own.

    Extensions are not included: pg_trgm deliberately survives a downgrade (specification
    3.2), and its own types are base types, not enums or domains.
    """
    with engine.connect() as conn:
        tables = set(inspect(conn).get_table_names(schema="public")) - {"alembic_version"}
        enums = _types_of_kind(conn, "e")
        domains = _types_of_kind(conn, "d")
        indexes = set(
            conn.execute(
                text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
                )
            ).scalars()
        )
    return tables, enums, domains, indexes


NOTHING: SchemaObjects = (set(), set(), set(), set())
EVERYTHING_0002: SchemaObjects = (TABLES_0002, TYPES_0002, DOMAINS_0002, INDEXES_0002)
EVERYTHING_0003: SchemaObjects = (
    TABLES_0002 | TABLES_0003,
    TYPES_0002,
    DOMAINS_0002 | DOMAINS_0003,
    INDEXES_0002 | INDEXES_0003,
)


def _pg_trgm_installed(engine: Engine) -> bool:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm')")
        ).scalar_one()


def _seeded_categories(engine: Engine) -> dict[str, int]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT name, expiry_warning_days FROM product_categories"))
        return {name: days for name, days in rows}


SRS_DEFAULT_WINDOWS = {
    "Dairy": 2,
    "Bakery": 1,
    "Fruits and vegetables": 2,
    "Packaged food": 7,
    "Frozen food": 14,
    "Other": 7,
}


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


def _copied_scripts(tmp_path: Path, revision_id: str, old: str, new: str) -> Path:
    """A copy of the migration scripts with ``old`` replaced by ``new`` in one revision."""
    scripts = tmp_path / "alembic"
    shutil.copytree(BACKEND_ROOT / "alembic", scripts, ignore=shutil.ignore_patterns("__pycache__"))
    [revision] = scripts.glob(f"versions/*_{revision_id}_*.py")
    source = revision.read_text(encoding="utf-8")
    assert source.count(old) == 1, f"{old!r} must occur exactly once in revision {revision_id}"
    revision.write_text(source.replace(old, new), encoding="utf-8")
    return scripts


def _config_for(scripts: Path, database_url: URL) -> Config:
    config = alembic_config(database_url)
    config.attributes["configure_logger"] = False
    config.set_main_option("script_location", str(scripts))
    return config


def _failing_migration_scripts(tmp_path: Path) -> Path:
    """A copy of the migration scripts in which 0002 fails after creating its objects."""
    marker = "\n\ndef downgrade()"
    failure = """
    created = op.get_bind().exec_driver_sql(
        "SELECT count(*) FROM pg_tables WHERE schemaname = 'public' "
        "AND tablename <> 'alembic_version'"
    ).scalar_one()
    raise RuntimeError(f"simulated failure after creating {created} tables")
"""
    return _copied_scripts(tmp_path, "0002", marker, failure + marker)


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
        assert _schema_objects(sync_engine) == EVERYTHING_0003
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")


def test_downgrade_from_0002_removes_every_object(
    migrations_database_url: URL, sync_engine: Engine
) -> None:
    try:
        run_alembic(migrations_database_url, "downgrade", "0002")
        assert _schema_objects(sync_engine) == EVERYTHING_0002

        run_alembic(migrations_database_url, "downgrade", "0001")

        assert _current_revisions(sync_engine) == ["0001"]
        assert _schema_objects(sync_engine) == NOTHING
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")
    assert _current_revisions(sync_engine) == list(expected_head_revisions())


# --- Revision 0003: product catalogue (specification 3.2, 3.3) ---------------------------------


def test_head_is_0003() -> None:
    assert expected_head_revisions() == ("0003",)


def test_pg_trgm_is_installed_at_head(migrations_database_url: URL, sync_engine: Engine) -> None:
    run_alembic(migrations_database_url, "upgrade", "head")

    assert _pg_trgm_installed(sync_engine)


def test_upgrade_from_0002_to_0003_installs_pg_trgm_and_seeds_categories(
    migrations_database_url: URL, sync_engine: Engine
) -> None:
    try:
        run_alembic(migrations_database_url, "downgrade", "0002")
        # As on a server where pg_trgm was never installed: 0003 must create it itself.
        with sync_engine.begin() as conn:
            conn.execute(text("DROP EXTENSION IF EXISTS pg_trgm"))
        assert _schema_objects(sync_engine) == EVERYTHING_0002
        assert not _pg_trgm_installed(sync_engine)

        run_alembic(migrations_database_url, "upgrade", "0003")

        assert _current_revisions(sync_engine) == ["0003"]
        assert _schema_objects(sync_engine) == EVERYTHING_0003
        assert _pg_trgm_installed(sync_engine)
        assert _seeded_categories(sync_engine) == SRS_DEFAULT_WINDOWS
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")


def test_downgrade_from_0003_removes_the_catalogue_but_keeps_pg_trgm(
    migrations_database_url: URL, sync_engine: Engine
) -> None:
    try:
        run_alembic(migrations_database_url, "upgrade", "head")
        assert _schema_objects(sync_engine) == EVERYTHING_0003

        run_alembic(migrations_database_url, "downgrade", "0002")

        assert _current_revisions(sync_engine) == ["0002"]
        assert _schema_objects(sync_engine) == EVERYTHING_0002  # tables and domain gone
        # Left installed on purpose: it may predate 0003 and others may use it (3.2).
        assert _pg_trgm_installed(sync_engine)

        # Reversible: upgrading again (with pg_trgm already present) restores everything.
        run_alembic(migrations_database_url, "upgrade", "0003")
        assert _schema_objects(sync_engine) == EVERYTHING_0003
        assert _seeded_categories(sync_engine) == SRS_DEFAULT_WINDOWS
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")


_TRIGRAM_INDEX_OPCLASSES = text(
    "SELECT i.relname, am.amname, n.nspname, oc.opcname FROM pg_index x "
    "JOIN pg_class i ON i.oid = x.indexrelid "
    "JOIN pg_am am ON am.oid = i.relam "
    "JOIN pg_opclass oc ON oc.oid = x.indclass[0] "
    "JOIN pg_namespace n ON n.oid = oc.opcnamespace "
    "WHERE i.relname IN ('ix_products_name_trgm', 'ix_products_sku_trgm')"
)


@pytest.mark.parametrize(
    "schema",
    ["trgm_elsewhere", "Trgm Elsewhere", ":probe", "trgm%s"],
    ids=["plain", "quoted", "colon", "percent"],
)
def test_pg_trgm_outside_the_search_path_is_found_through_its_own_schema(
    migrations_database_url: URL, sync_engine: Engine, schema: str
) -> None:
    # Some managed databases already have pg_trgm in a dedicated schema. 0003 must find
    # gin_trgm_ops there instead of relying on the search path (PR #3 review, P2-1). The
    # quoted name proves the schema identifier is quoted, not pasted in as written; the
    # colon name proves it is not parsed as a SQLAlchemy bind parameter (review P3-1), and
    # the percent name that psycopg does not rewrite it as a placeholder.
    quoted = '"' + schema.replace('"', '""') + '"'

    def ddl(conn: Connection, sql: str) -> None:
        # Raw and parameterless, like the migration: text() would parse ":probe", and
        # psycopg would rewrite "%s".
        conn.exec_driver_sql(sql, execution_options={"no_parameters": True})

    narrow_path = migrations_database_url.update_query_dict({"options": "-c search_path=public"})
    try:
        run_alembic(migrations_database_url, "downgrade", "0002")
        with sync_engine.begin() as conn:
            ddl(conn, "DROP EXTENSION IF EXISTS pg_trgm")
            ddl(conn, f"CREATE SCHEMA {quoted}")
            ddl(conn, f"CREATE EXTENSION pg_trgm SCHEMA {quoted}")
        narrow = create_engine(narrow_path)
        try:
            with narrow.connect() as conn:
                searched = conn.execute(text("SELECT current_schemas(false)")).scalar_one()
        finally:
            narrow.dispose()
        assert schema not in searched

        run_alembic(narrow_path, "upgrade", "0003")

        assert _current_revisions(sync_engine) == ["0003"]
        assert _schema_objects(sync_engine) == EVERYTHING_0003
        with sync_engine.connect() as conn:
            opclasses = {row[0]: tuple(row[1:]) for row in conn.execute(_TRIGRAM_INDEX_OPCLASSES)}
        assert opclasses == {
            "ix_products_name_trgm": ("gin", schema, "gin_trgm_ops"),
            "ix_products_sku_trgm": ("gin", schema, "gin_trgm_ops"),
        }
    finally:
        run_alembic(migrations_database_url, "downgrade", "0002")
        with sync_engine.begin() as conn:
            ddl(conn, "DROP EXTENSION IF EXISTS pg_trgm")
            ddl(conn, f"DROP SCHEMA IF EXISTS {quoted}")
        run_alembic(migrations_database_url, "upgrade", "head")


def test_offline_sql_for_0003_queries_nothing_and_keeps_the_plain_operator_class(
    migrations_database_url: URL,
) -> None:
    # `alembic upgrade --sql` has no server to ask where pg_trgm lives, so it emits the
    # unqualified operator class and none of the online-only catalogue queries.
    config = alembic_config(migrations_database_url)
    config.attributes["configure_logger"] = False
    config.output_buffer = io.StringIO()

    command.upgrade(config, "0002:0003", sql=True)

    script = config.output_buffer.getvalue()
    assert "CREATE EXTENSION IF NOT EXISTS pg_trgm" in script
    assert "USING gin (name gin_trgm_ops)" in script
    assert "USING gin (sku gin_trgm_ops)" in script
    assert "pg_available_extensions" not in script
    assert "pg_extension" not in script


def _assert_failed_0003_left_0002(sync_engine: Engine) -> None:
    """A failed 0003 rolls back completely: the database is exactly at 0002."""
    assert _current_revisions(sync_engine) == ["0002"]
    assert _schema_objects(sync_engine) == EVERYTHING_0002


# The availability query, as written in revision 0003, and a simulated "no such extension".
_AVAILABILITY_QUERY = "WHERE name = 'pg_trgm'\""
_NOT_AVAILABLE = "WHERE name = 'pg_trgm_simulated_unavailable'\""


def test_pg_trgm_unavailable_fails_with_the_documented_message(
    migrations_database_url: URL, sync_engine: Engine, tmp_path: Path
) -> None:
    scripts = _copied_scripts(tmp_path, "0003", _AVAILABILITY_QUERY, _NOT_AVAILABLE)
    try:
        run_alembic(migrations_database_url, "downgrade", "0002")

        with pytest.raises(RuntimeError) as failure:
            command.upgrade(_config_for(scripts, migrations_database_url), "head")

        assert str(failure.value) == PG_TRGM_UNAVAILABLE_MESSAGE
        _assert_failed_0003_left_0002(sync_engine)

        # Never a silently different schema: the retry with the real scripts succeeds.
        run_alembic(migrations_database_url, "upgrade", "head")
        assert _schema_objects(sync_engine) == EVERYTHING_0003
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")


# CREATE EXTENSION as written in revision 0003, replaced by a statement that fails the way a
# role without CREATE privilege does (SQLSTATE 42501). The development role is a superuser,
# so the real failure cannot happen here.
_CREATE_EXTENSION = 'CREATE_PG_TRGM_SQL = "CREATE EXTENSION IF NOT EXISTS pg_trgm"'


def _create_extension_failing_with(sqlstate_name: str) -> str:
    return (
        'CREATE_PG_TRGM_SQL = "DO $$ BEGIN RAISE EXCEPTION '
        f"'simulated CREATE EXTENSION failure' USING ERRCODE = '{sqlstate_name}'; "
        'END $$"'
    )


def test_pg_trgm_privilege_error_fails_with_the_documented_message(
    migrations_database_url: URL, sync_engine: Engine, tmp_path: Path
) -> None:
    scripts = _copied_scripts(
        tmp_path,
        "0003",
        _CREATE_EXTENSION,
        _create_extension_failing_with("insufficient_privilege"),
    )
    try:
        run_alembic(migrations_database_url, "downgrade", "0002")

        with pytest.raises(RuntimeError) as failure:
            command.upgrade(_config_for(scripts, migrations_database_url), "head")

        assert str(failure.value) == PG_TRGM_PRIVILEGE_MESSAGE
        # The database's own error stays attached for diagnosis.
        assert isinstance(failure.value.__cause__, DBAPIError)
        assert failure.value.__cause__.orig.sqlstate == "42501"
        _assert_failed_0003_left_0002(sync_engine)
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")


def test_other_create_extension_errors_are_not_reworded(
    migrations_database_url: URL, sync_engine: Engine, tmp_path: Path
) -> None:
    scripts = _copied_scripts(
        tmp_path, "0003", _CREATE_EXTENSION, _create_extension_failing_with("feature_not_supported")
    )
    try:
        run_alembic(migrations_database_url, "downgrade", "0002")

        with pytest.raises(DBAPIError) as failure:
            command.upgrade(_config_for(scripts, migrations_database_url), "head")

        assert failure.value.orig.sqlstate == "0A000"
        assert "simulated CREATE EXTENSION failure" in str(failure.value)
        _assert_failed_0003_left_0002(sync_engine)
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")
