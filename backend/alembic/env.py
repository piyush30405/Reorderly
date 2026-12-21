"""Alembic migration environment (async SQLAlchemy, psycopg 3)."""

import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import URL, Connection
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context
from app.core.migrations import DATABASE_URL_ATTRIBUTE
from app.shared.models import Base

# Import every module's models here as they are added (Phase 2 onwards) so that
# autogenerate can see them, e.g. `import app.modules.auth.models` (with a noqa F401).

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
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_sync_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    # Bounded connect so an unresponsive database fails fast (the dev start script retries)
    # instead of hanging the migration step indefinitely.
    engine = create_async_engine(
        _database_url(), poolclass=pool.NullPool, connect_args={"connect_timeout": 5}
    )
    async with engine.connect() as connection:
        await connection.run_sync(_run_sync_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
