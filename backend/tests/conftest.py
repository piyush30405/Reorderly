"""Shared pytest fixtures.

Integration tests run against a **real PostgreSQL** database (docs/adr/0004). The test
database URL is assembled like the application's: from the ``POSTGRES_*`` connection parts
with ``TEST_POSTGRES_DB`` as the database name (``TEST_DATABASE_URL`` is an optional
full-URL override). The suite refuses to run against a database whose name does not end
in ``_test`` because it migrates the schema down and up.

Tests that change the schema use a second database (``..._migrations_test``), so the main
test database is migrated once per session and never downgraded afterwards. Its tables are
emptied before every test and the seeded product categories restored from a snapshot, with
their original ids (Phase 2 specification, section 11). The suite runs serially: the
databases are shared, so pytest-xdist workers are refused.
"""

import functools
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from alembic import command
from app.core.config import Settings
from app.core.migrations import alembic_config, expected_head_revisions
from app.main import create_app

TEST_JWT_SECRET = "test-only-jwt-secret-key-never-use-outside-tests"

# Emptied before every test (specification 11, step 3). product_categories is then refilled
# from the session's snapshot of the rows migration 0003 seeded.
DATA_TABLES = (
    "audit_logs",
    "login_attempts",
    "refresh_tokens",
    "refresh_token_families",
    "products",
    "product_categories",
    "users",
)

CATEGORY_COLUMNS = ("id", "name", "expiry_warning_days", "created_at", "updated_at")
_SELECT_CATEGORIES = text(f"SELECT {', '.join(CATEGORY_COLUMNS)} FROM product_categories")
_INSERT_CATEGORY = text(
    f"INSERT INTO product_categories ({', '.join(CATEGORY_COLUMNS)}) "
    f"VALUES ({', '.join(':' + column for column in CATEGORY_COLUMNS)})"
)

CategorySnapshot = Sequence[Mapping[str, Any]]


def pytest_configure(config: pytest.Config) -> None:
    if os.environ.get("PYTEST_XDIST_WORKER"):
        pytest.exit(
            "Running under pytest-xdist is not supported: the tests share their databases. "
            "Run the suite serially.",
            returncode=2,
        )


def _test_database_url() -> URL:
    override = os.environ.get("TEST_DATABASE_URL")
    if override:
        url = make_url(override)
    else:
        test_db = os.environ.get("TEST_POSTGRES_DB")
        if not test_db:
            pytest.exit(
                "TEST_POSTGRES_DB (or TEST_DATABASE_URL) is not set. Run the suite through "
                "Docker Compose: `docker compose run --rm backend pytest`",
                returncode=2,
            )
        try:
            base = Settings().sqlalchemy_database_url
        except ValidationError as exc:
            pytest.exit(f"Database connection settings are incomplete: {exc}", returncode=2)
        url = base.set(database=test_db)
    database = url.database or ""
    if not database.endswith("_test"):
        pytest.exit(
            f"Refusing to run tests against database {database!r}: name must end in '_test'.",
            returncode=2,
        )
    return url


def ensure_test_database_exists(url: URL) -> None:
    """Create ``url.database`` on its server if it does not exist yet.

    The Compose init script creates the test database only when the PostgreSQL volume is
    first initialised, so volumes created before it (or after renaming POSTGRES_DB) lack
    it. Only databases named ``*_test`` are ever created; nothing is ever dropped.
    """
    name = url.database or ""
    if not name.endswith("_test"):
        raise ValueError(f"Refusing to create database {name!r}: name must end in '_test'.")
    # CREATE DATABASE cannot run inside a transaction, and must be issued from another
    # database on the same server: use the standard "postgres" maintenance database.
    admin = create_engine(
        url.set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool
    )
    try:
        with admin.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": name}
            ).scalar()
            if exists is None:
                quoted = conn.dialect.identifier_preparer.quote(name)
                conn.execute(text(f"CREATE DATABASE {quoted}"))
    finally:
        admin.dispose()


def settings_for(url: URL, **overrides: Any) -> Settings:
    """Settings pointing at ``url``, passed as separate parts (like production config)."""
    values: dict[str, Any] = {
        "environment": "test",
        "jwt_secret_key": TEST_JWT_SECRET,
        "postgres_host": url.host,
        "postgres_port": url.port or 5432,
        "postgres_user": url.username,
        "postgres_password": url.password,
        "postgres_db": url.database,
    }
    values.update(overrides)
    return Settings(**values)


def run_alembic(database_url: URL, action: str, target: str) -> None:
    config = alembic_config(database_url)
    config.attributes["configure_logger"] = False
    getattr(command, action)(config, target)


def _provision(url: URL) -> URL:
    try:
        ensure_test_database_exists(url)
    except SQLAlchemyError as exc:
        pytest.exit(
            f"Could not find or create test database {url.database!r}: "
            f"{type(exc).__name__}. Is the db service running?",
            returncode=2,
        )
    return url


@pytest.fixture(scope="session")
def test_database_url() -> URL:
    return _provision(_test_database_url())


@pytest.fixture(scope="session")
def migrations_database_url(test_database_url: URL) -> URL:
    """The database for schema-changing tests. Leave it at head after changing it."""
    name = (test_database_url.database or "").removesuffix("_test")
    return _provision(test_database_url.set(database=f"{name}_migrations_test"))


@pytest.fixture(scope="session", autouse=True)
def migrated_database(test_database_url: URL) -> Iterator[None]:
    """Start every session from a clean schema at the migration head."""
    run_alembic(test_database_url, "downgrade", "base")
    run_alembic(test_database_url, "upgrade", "head")
    yield


@functools.cache
def _code_head_revisions() -> list[str]:
    # Reading the migration scripts takes about 30 ms; they cannot change during a run.
    return list(expected_head_revisions())


def read_categories(conn: Connection) -> list[dict[str, Any]]:
    """Every ``product_categories`` row, all columns, sorted by id (in Python, so the order
    is the same one ``reset_data_tables`` sorts the snapshot into)."""
    rows = (dict(row) for row in conn.execute(_SELECT_CATEGORIES).mappings())
    return sorted(rows, key=lambda row: row["id"])


def reset_data_tables(engine: Engine, categories: CategorySnapshot) -> None:
    """Empty the data tables and restore ``categories``, refusing anything but a fully
    migrated ``*_test`` database.

    The checks run every time. TRUNCATE itself (about 10 ms, mostly creating new table
    files) is skipped when the data tables are already empty and the categories are exactly
    the snapshot, which is the case before most tests; the result is the same clean state
    either way.
    """
    with engine.begin() as conn:
        name = conn.execute(text("SELECT current_database()")).scalar_one()
        if not name.endswith("_test"):
            raise RuntimeError(f"Refusing to truncate {name!r}: name must end in '_test'.")
        current = sorted(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())
        if current != _code_head_revisions():
            raise RuntimeError(
                f"Refusing to truncate {name!r}: it is at revision {current}, not at head."
            )
        if not categories:
            # Restoring nothing would leave every later test without the seeded categories.
            raise RuntimeError("Refusing to reset: the category snapshot is empty.")
        # A test that leaked an open transaction fails here instead of hanging the suite.
        conn.execute(text("SET LOCAL lock_timeout = '5s'"))
        others = [table for table in DATA_TABLES if table != "product_categories"]
        has_rows = " OR ".join(f"EXISTS (SELECT 1 FROM {table})" for table in others)
        snapshot = sorted((dict(row) for row in categories), key=lambda row: row["id"])
        if conn.execute(text(f"SELECT {has_rows}")).scalar_one() or (
            read_categories(conn) != snapshot
        ):
            conn.execute(text(f"TRUNCATE {', '.join(DATA_TABLES)} RESTART IDENTITY CASCADE"))
            conn.execute(_INSERT_CATEGORY, snapshot)


@pytest.fixture(scope="session")
def data_engine(test_database_url: URL, migrated_database: None) -> Iterator[Engine]:
    engine = create_engine(test_database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def category_snapshot(data_engine: Engine) -> CategorySnapshot:
    """The categories migration 0003 seeded, read once the data database reaches head.

    Taken before the first test's reset (every test's ``clean_database`` depends on it), so
    it holds the seeded rows exactly, ids and timestamps included (specification 11, step 2).
    """
    with data_engine.connect() as conn:
        rows = read_categories(conn)
    if not rows:
        pytest.exit("product_categories is empty at head: migration 0003 seeds it.", returncode=2)
    return tuple(rows)


@pytest.fixture(autouse=True)
def clean_database(data_engine: Engine, category_snapshot: CategorySnapshot) -> None:
    """Reset *before* each test, so a crashed test cannot leak state into the next."""
    reset_data_tables(data_engine, category_snapshot)


@pytest.fixture
async def db_session(test_database_url: URL) -> AsyncIterator[AsyncSession]:
    """A session on the data-test database, configured like the application's."""
    engine = create_async_engine(test_database_url, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False, autoflush=False) as session:
            yield session
    finally:
        await engine.dispose()


@pytest.fixture
def make_settings(test_database_url: URL) -> Callable[..., Settings]:
    def _make(**overrides: Any) -> Settings:
        return settings_for(test_database_url, **overrides)

    return _make


ClientFactory = Callable[..., Awaitable[tuple[FastAPI, AsyncClient]]]


@pytest.fixture
async def make_client(make_settings: Callable[..., Settings]) -> AsyncIterator[ClientFactory]:
    """Build an app + HTTP client; resources are cleaned up after the test."""
    created: list[tuple[FastAPI, AsyncClient]] = []

    async def _make(
        settings: Settings | None = None, configure: Callable[[FastAPI], None] | None = None
    ) -> tuple[FastAPI, AsyncClient]:
        app = create_app(settings or make_settings())
        if configure is not None:
            configure(app)
        # raise_app_exceptions=False lets tests observe the 500 handler's response.
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        client = AsyncClient(transport=transport, base_url="http://testserver")
        created.append((app, client))
        return app, client

    yield _make

    for app, client in created:
        await client.aclose()
        await app.state.database.dispose()


@pytest.fixture
async def client(make_client: ClientFactory) -> AsyncClient:
    _, http_client = await make_client()
    return http_client
