"""The test session provisions its database even on a pre-existing PostgreSQL volume.

The Compose init script that creates ``reorderly_test`` only runs when the data volume is
first created, so volumes created earlier (or a renamed ``POSTGRES_DB``) lack it.
"""

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.pool import NullPool

from tests.conftest import ensure_test_database_exists

PROBE_DATABASE = "reorderly_provision_probe_test"


@pytest.fixture
def admin_engine(test_database_url: URL) -> Iterator[Engine]:
    engine = create_engine(
        test_database_url.set(database="postgres"),
        isolation_level="AUTOCOMMIT",
        poolclass=NullPool,
    )
    try:
        yield engine
    finally:
        engine.dispose()


def _database_exists(engine: Engine, name: str) -> bool:
    with engine.connect() as conn:
        found = conn.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": name}
        ).scalar()
    return found is not None


def _drop_probe(engine: Engine) -> None:
    with engine.connect() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS {PROBE_DATABASE}"))


def test_missing_test_database_is_created(test_database_url: URL, admin_engine: Engine) -> None:
    _drop_probe(admin_engine)
    assert not _database_exists(admin_engine, PROBE_DATABASE)
    try:
        ensure_test_database_exists(test_database_url.set(database=PROBE_DATABASE))

        assert _database_exists(admin_engine, PROBE_DATABASE)
        # Idempotent: a second call on an existing database is a no-op.
        ensure_test_database_exists(test_database_url.set(database=PROBE_DATABASE))
    finally:
        _drop_probe(admin_engine)


def test_refuses_to_create_a_database_not_named_test(test_database_url: URL) -> None:
    with pytest.raises(ValueError, match="_test"):
        ensure_test_database_exists(test_database_url.set(database="reorderly_dev"))
