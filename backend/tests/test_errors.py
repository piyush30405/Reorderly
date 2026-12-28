"""Structured error envelope (NFR-01)."""

from typing import ClassVar

import pytest
from fastapi import FastAPI, status

from app.core.errors import AppError, NotFoundError
from tests.conftest import ClientFactory


class _ConflictForTest(AppError):
    status_code = status.HTTP_409_CONFLICT
    code = "test_conflict"


class _UnavailableForTest(AppError):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "service_unavailable"
    headers: ClassVar = {"Retry-After": "1"}


def _add_test_routes(app: FastAPI) -> None:
    @app.get("/_test/boom")
    async def boom() -> None:
        raise RuntimeError("internal detail that must stay server-side")

    @app.get("/_test/items/{item_id}")
    async def item(item_id: int) -> dict[str, int]:
        return {"item_id": item_id}

    @app.get("/_test/conflict")
    async def conflict() -> None:
        raise _ConflictForTest("Simulated domain conflict", details={"field": "quantity"})

    @app.get("/_test/headers")
    async def with_headers() -> None:
        raise _ConflictForTest("Too soon", headers={"Retry-After": "7"})

    @app.get("/_test/class-headers")
    async def with_class_headers() -> None:
        raise _UnavailableForTest("Busy")

    @app.get("/_test/missing/{item_id}")
    async def missing(item_id: str) -> None:
        raise NotFoundError("Product")


def _assert_envelope(body: dict, code: str) -> None:
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "details"}
    assert body["error"]["code"] == code
    assert body["error"]["message"]


async def test_unknown_route_returns_structured_404(make_client: ClientFactory) -> None:
    _, client = await make_client()

    response = await client.get("/api/v1/does-not-exist")

    assert response.status_code == 404
    _assert_envelope(response.json(), "not_found")


async def test_validation_error_returns_structured_422(make_client: ClientFactory) -> None:
    _, client = await make_client(configure=_add_test_routes)

    response = await client.get("/_test/items/not-a-number")

    assert response.status_code == 422
    body = response.json()
    _assert_envelope(body, "validation_error")
    assert body["error"]["details"][0]["location"] == ["path", "item_id"]


async def test_app_error_uses_its_status_and_code(make_client: ClientFactory) -> None:
    _, client = await make_client(configure=_add_test_routes)

    response = await client.get("/_test/conflict")

    assert response.status_code == 409
    body = response.json()
    _assert_envelope(body, "test_conflict")
    assert body["error"]["details"] == {"field": "quantity"}


async def test_unhandled_exception_returns_500_without_internals(
    make_client: ClientFactory,
) -> None:
    _, client = await make_client(configure=_add_test_routes)

    response = await client.get("/_test/boom")

    assert response.status_code == 500
    _assert_envelope(response.json(), "internal_error")
    assert "internal detail" not in response.text


@pytest.mark.parametrize(
    ("path", "status_code", "retry_after"),
    [("/_test/headers", 409, "7"), ("/_test/class-headers", 503, "1")],
)
async def test_app_error_headers_reach_the_response(
    make_client: ClientFactory, path: str, status_code: int, retry_after: str
) -> None:
    _, client = await make_client(configure=_add_test_routes)

    response = await client.get(path)

    assert response.status_code == status_code
    assert response.headers["Retry-After"] == retry_after


async def test_not_found_error_is_a_structured_404_that_names_no_id(
    make_client: ClientFactory,
) -> None:
    _, client = await make_client(configure=_add_test_routes)

    response = await client.get("/_test/missing/secret-id-1234")

    assert response.status_code == 404
    body = response.json()
    _assert_envelope(body, "not_found")
    assert body["error"] == {"code": "not_found", "message": "Product not found.", "details": None}
    assert "secret-id-1234" not in response.text


async def test_app_error_without_headers_adds_none(make_client: ClientFactory) -> None:
    _, client = await make_client(configure=_add_test_routes)

    response = await client.get("/_test/conflict")

    assert "Retry-After" not in response.headers
    assert AppError.headers is None
