"""Exact JSON number parsing: no float rounding, and bad input is a 422, never a 500."""

from collections.abc import Callable, Iterator
from decimal import Decimal

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from httpx import Response
from pydantic import BaseModel

from app.core.config import Settings
from app.core.json_body import DecimalJSONRoute
from app.main import create_app
from tests.conftest import ClientFactory


class _Body(BaseModel):
    value: Decimal | None = None
    count: int | None = None
    flag: bool | None = None


def _add_routes(app: FastAPI) -> None:
    router = APIRouter(route_class=DecimalJSONRoute)

    @router.post("/echo")
    async def echo(body: _Body) -> dict[str, str]:
        return {name: str(value) for name, value in body if value is not None}

    app.include_router(router, prefix="/_test")


async def _post(make_client: ClientFactory, content: str | bytes) -> Response:
    _, client = await make_client(configure=_add_routes)
    return await client.post(
        "/_test/echo", content=content, headers={"Content-Type": "application/json"}
    )


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        ("12.340000000000000001", "12.340000000000000001"),
        ("1.005", "1.005"),
        ("0.1000000000000000000000000000000001", "0.1000000000000000000000000000000001"),
        ('"12.340000000000000001"', "12.340000000000000001"),
        ("1e308", "1E+308"),  # within the floating-point range: kept exact
        ("1e-400", "1E-400"),  # float parsing silently turned this into 0
        ("7", "7"),
    ],
)
async def test_numbers_are_preserved_exactly(
    make_client: ClientFactory, number: str, expected: str
) -> None:
    response = await _post(make_client, f'{{"value": {number}}}')

    assert response.status_code == 200
    assert response.json() == {"value": expected}


async def test_integers_and_booleans_still_work(make_client: ClientFactory) -> None:
    response = await _post(make_client, '{"count": 3, "flag": true}')
    assert response.json() == {"count": "3", "flag": "True"}

    response = await _post(make_client, '{"count": 2.0, "flag": false}')
    assert response.json() == {"count": "2", "flag": "False"}

    response = await _post(make_client, '{"count": 1.0000000000000000001}')
    assert response.status_code == 422  # float parsing would have accepted this as 1


@pytest.mark.parametrize(
    "content",
    [
        '{"value": NaN}',
        '{"value": Infinity}',
        '{"value": -Infinity}',
        '{"value": ' + "9" * 5000 + "}",
        "[" * 100_000 + "]" * 100_000,
        '{"count": 1e100000000}',
        '{"count": 1e-100000000}',
        '{"value": 1e9999999999999999999}',
        '{"value": 1.' + "1" * 5000 + "}",
        '{"value": ',
        '{"value": 1e400}',
        '{"value": -1e400}',
        '{"value": 1.8e308}',
    ],
    ids=[
        "nan",
        "infinity",
        "negative-infinity",
        "huge-integer",
        "deep-nesting",
        "huge-exponent",
        "tiny-exponent",
        "unrepresentable-exponent",
        "very-long-number",
        "truncated",
        "beyond-float-range",
        "beyond-float-range-negative",
        "just-beyond-float-range",
    ],
)
async def test_unacceptable_json_is_a_422(make_client: ClientFactory, content: str | bytes) -> None:
    response = await _post(make_client, content)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_largest_float_is_still_accepted(make_client: ClientFactory) -> None:
    response = await _post(make_client, '{"value": 1.7976931348623157e308}')

    assert response.status_code == 200
    assert response.json() == {"value": "1.7976931348623157E+308"}


async def test_body_that_is_not_utf8_keeps_fastapis_400(make_client: ClientFactory) -> None:
    # Unchanged from FastAPI's own behaviour before exact parsing was introduced.
    response = await _post(make_client, b'{"value": "\xff"}')

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_request"


def _api_routes(routes: list) -> Iterator[APIRoute]:
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif hasattr(route, "original_router"):  # FastAPI includes routers lazily
            yield from _api_routes(route.original_router.routes)


async def test_every_api_route_parses_json_exactly(
    make_settings: Callable[..., Settings],
) -> None:
    app = create_app(make_settings())
    routes = list(_api_routes(app.routes))
    documented = sum(len(operations) for operations in app.openapi()["paths"].values())
    await app.state.database.dispose()

    # Guards the walk itself: it must find every operation, or this test proves nothing.
    assert documented > 0
    assert sum(len(route.methods) for route in routes) == documented
    assert [route.path for route in routes if not isinstance(route, DecimalJSONRoute)] == []
