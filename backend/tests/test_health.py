"""Liveness and readiness endpoints, exercised against real PostgreSQL."""

from collections.abc import Iterator

import pytest
from httpx import AsyncClient

from app.core.migrations import expected_head_revisions
from tests.conftest import ClientFactory, run_alembic

# Port 1 on loopback refuses connections immediately, giving a fast, deterministic failure.
UNREACHABLE_PASSWORD = "s3cret-must-not-leak"
UNREACHABLE_URL = (
    f"postgresql+psycopg://reorderly:{UNREACHABLE_PASSWORD}@127.0.0.1:1/reorderly_test"
)


async def test_liveness_returns_ok(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "reorderly-backend"
    assert body["environment"] == "test"
    assert body["version"]
    assert body["timestamp"].endswith(("Z", "+00:00"))


async def test_liveness_does_not_depend_on_database(make_client: ClientFactory, make_settings):
    _, client = await make_client(make_settings(database_url=UNREACHABLE_URL))

    response = await client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


async def test_readiness_ok_when_database_is_migrated(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"]["database"]["status"] == "ok"
    assert body["checks"]["database"]["latency_ms"] >= 0
    migrations = body["checks"]["migrations"]
    assert migrations["status"] == "ok"
    assert migrations["current"] == migrations["expected"] == list(expected_head_revisions())


async def test_readiness_503_when_database_unreachable(
    make_client: ClientFactory, make_settings
) -> None:
    settings = make_settings(
        database_url=UNREACHABLE_URL,
        database_connect_timeout_seconds=1,
        readiness_timeout_seconds=2,
    )
    _, client = await make_client(settings)

    response = await client.get("/api/v1/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"]["status"] == "error"
    assert body["checks"]["database"]["error"]
    assert body["checks"]["migrations"]["status"] == "error"
    # Credentials and connection details must never reach the client.
    assert UNREACHABLE_PASSWORD not in response.text
    assert "127.0.0.1" not in response.text


@pytest.fixture
def unmigrated_database(test_database_url: str) -> Iterator[None]:
    run_alembic(test_database_url, "downgrade", "base")
    try:
        yield
    finally:
        run_alembic(test_database_url, "upgrade", "head")


@pytest.mark.usefixtures("unmigrated_database")
async def test_readiness_503_when_migrations_not_applied(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"]["status"] == "ok"
    migrations = body["checks"]["migrations"]
    assert migrations["status"] == "error"
    assert migrations["current"] == []
    assert migrations["expected"] == list(expected_head_revisions())
