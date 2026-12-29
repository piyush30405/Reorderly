"""Alembic migration environment (async SQLAlchemy, psycopg 3)."""

import asyncio
import concurrent.futures
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import URL, Connection
from sqlalchemy.ext.asyncio import create_async_engine

import app.modules.audit.models
import app.modules.auth.models
import app.modules.products.models  # noqa: F401
from alembic import context
from app.core.migrations import DATABASE_URL_ATTRIBUTE
from app.shared.models import Base

# Every module's models are imported above (add new ones there) so that autogenerate can
# see them in Base.metadata.

config = context.config

# Only configure logging when invoked from the CLI; tests call Alembic programmatically
# and must keep pytest's logging handlers intact.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _database_url() -> URL:
    # An explicit URL object (set by tests via app.core.migrations.alembic_config) wins;
    # otherwise use the application's settings (POSTGRES_* parts or DATABASE_URL).
    explicit = config.attributes.get(DATABASE_URL_ATTRIBUTE)
    if explicit is not None:
        return explicit
    from app.core.config import get_settings

    return get_settings().sqlalchemy_database_url


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        # Each revision commits on its own, so a failing revision leaves the database
        # at the previous one.
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_sync_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        # Each revision commits on its own, so a failing revision leaves the database
        # at the previous one.
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    # Bounded connect so an unresponsive database fails fast (the dev start script retries)
    # instead of hanging the migration step indefinitely.
    engine = create_async_engine(
        _database_url(), poolclass=pool.NullPool, connect_args={"connect_timeout": 5}
    )
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run_sync_migrations)
    finally:
        # Release the engine on every path, including a failed migration.
        await engine.dispose()


def _run_online() -> None:
    """Run the async migration whether or not this thread already has a running loop.

    The Alembic CLI has no loop, so asyncio.run() is used directly. A synchronous caller
    inside a running loop (for example an async test or fixture calling the command API)
    cannot use asyncio.run() in its thread, so the migration runs on a fresh loop in a
    worker thread and this call blocks until it finishes, like any synchronous command.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(run_migrations_online())
        return
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(lambda: asyncio.run(run_migrations_online())).result()


if context.is_offline_mode():
    run_migrations_offline()
else:
    _run_online()
