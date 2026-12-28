"""Liveness and readiness endpoints, exercised against real PostgreSQL."""

import asyncio
import time
from collections.abc import AsyncIterator, Iterator

import pytest
from httpx import AsyncClient
from sqlalchemy.engine import URL

from app.core.migrations import expected_head_revisions
from tests.conftest import ClientFactory, run_alembic, settings_for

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
async def silent_database_port() -> AsyncIterator[int]:
    """A TCP server that accepts connections but never speaks.

    This reproduces the common real outage mode (host up or packets dropped, PostgreSQL
    not answering): the driver connects and then waits, so only the readiness timeout
    can end the request. A refused port, by contrast, fails instantly.
    """
    held: list[asyncio.StreamWriter] = []

    async def hold_open(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        held.append(writer)

    server = await asyncio.start_server(hold_open, host="127.0.0.1", port=0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield port
    finally:
        for writer in held:
            writer.close()
        server.close()
        await server.wait_closed()


async def test_readiness_503_when_database_does_not_respond(
    make_client: ClientFactory, make_settings, silent_database_port: int
) -> None:
    readiness_timeout = 0.5
    settings = make_settings(
        database_url=(
            f"postgresql+psycopg://reorderly:{UNREACHABLE_PASSWORD}"
            f"@127.0.0.1:{silent_database_port}/reorderly_test"
        ),
        # The driver's own connect timeout is longer, so the readiness timeout must fire.
        database_connect_timeout_seconds=10,
        readiness_timeout_seconds=readiness_timeout,
    )
    _, client = await make_client(settings)

    started = time.perf_counter()
    response = await client.get("/api/v1/health/ready")
    elapsed = time.perf_counter() - started

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"] == {
        "status": "error",
        "latency_ms": None,
        "error": "TimeoutError",
    }
    assert body["checks"]["migrations"]["status"] == "error"
    # Bounded by the readiness timeout, not the 10-second driver timeout.
    assert elapsed < readiness_timeout + 2
    assert UNREACHABLE_PASSWORD not in response.text


@pytest.fixture
def unmigrated_database(migrations_database_url: URL) -> Iterator[URL]:
    run_alembic(migrations_database_url, "downgrade", "base")
    try:
        yield migrations_database_url
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")


async def test_readiness_503_when_migrations_not_applied(
    make_client: ClientFactory, unmigrated_database: URL
) -> None:
    _, client = await make_client(settings_for(unmigrated_database))

    response = await client.get("/api/v1/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"]["status"] == "ok"
    migrations = body["checks"]["migrations"]
    assert migrations["status"] == "error"
    assert migrations["current"] == []
    assert migrations["expected"] == list(expected_head_revisions())
