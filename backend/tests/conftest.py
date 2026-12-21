"""Shared pytest fixtures.

Integration tests run against a **real PostgreSQL** database named by ``TEST_DATABASE_URL``
(docs/adr/0004). The suite refuses to run against a database whose name does not end in
``_test`` because it migrates the schema down and up.
"""

import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.engine import make_url

from alembic import command
from app.core.config import Settings
from app.core.migrations import alembic_config
from app.main import create_app


def _test_database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.exit(
            "TEST_DATABASE_URL is not set. Run the suite through Docker Compose: "
            "`docker compose run --rm backend pytest`",
            returncode=2,
        )
    database = make_url(url).database or ""
    if not database.endswith("_test"):
        pytest.exit(
            f"Refusing to run tests against database {database!r}: name must end in '_test'.",
            returncode=2,
        )
    return url


def run_alembic(database_url: str, action: str, target: str) -> None:
    config = alembic_config(database_url)
    config.attributes["configure_logger"] = False
    getattr(command, action)(config, target)


@pytest.fixture(scope="session")
def test_database_url() -> str:
    return _test_database_url()


@pytest.fixture(scope="session", autouse=True)
def migrated_database(test_database_url: str) -> Iterator[None]:
    """Start every session from a clean schema at the migration head."""
    run_alembic(test_database_url, "downgrade", "base")
    run_alembic(test_database_url, "upgrade", "head")
    yield


@pytest.fixture
def make_settings(test_database_url: str) -> Callable[..., Settings]:
    def _make(**overrides: Any) -> Settings:
        values: dict[str, Any] = {"database_url": test_database_url, "environment": "test"}
        values.update(overrides)
        return Settings(**values)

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
