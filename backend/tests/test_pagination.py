"""Shared pagination parameters and response schema."""

import pytest
from fastapi import APIRouter, FastAPI
from pydantic import BaseModel

from app.core.json_body import DecimalJSONRoute
from app.shared.pagination import Page, PaginationDep
from tests.conftest import ClientFactory


class _Item(BaseModel):
    name: str


def _add_routes(app: FastAPI) -> None:
    router = APIRouter(route_class=DecimalJSONRoute)

    @router.get("/_test/page")
    async def page(params: PaginationDep) -> Page[_Item]:
        return Page[_Item](
            items=[_Item(name="a")], total=1, limit=params.limit, offset=params.offset
        )

    app.include_router(router)


@pytest.mark.parametrize(
    ("query", "limit", "offset"),
    [("", 25, 0), ("?limit=1", 1, 0), ("?limit=100&offset=2147483647", 100, 2147483647)],
)
async def test_accepted_parameters_and_page_shape(
    make_client: ClientFactory, query: str, limit: int, offset: int
) -> None:
    _, client = await make_client(configure=_add_routes)

    response = await client.get(f"/_test/page{query}")

    assert response.status_code == 200
    assert response.json() == {
        "items": [{"name": "a"}],
        "total": 1,
        "limit": limit,
        "offset": offset,
    }


@pytest.mark.parametrize(
    "query",
    ["limit=0", "limit=101", "limit=1.5", "offset=-1", "offset=2147483648", f"offset={10**30}"],
)
async def test_out_of_bounds_parameters_are_422(make_client: ClientFactory, query: str) -> None:
    _, client = await make_client(configure=_add_routes)

    response = await client.get(f"/_test/page?{query}")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
