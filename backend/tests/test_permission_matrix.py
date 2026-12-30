"""The permission matrix, for every route the application registers (M8.5; ADR 0006
"Permission matrix"; Phase 2 specification sections 4, 12 and 14 criterion 2).

``MATRIX`` is the one table of who may call what. A route the application has but the table
lacks, or the reverse, fails the suite, so no endpoint can be added without a permission
decision. Each route is then called by four callers and the refusals are checked by their
error code, not only the status: a public ``POST /auth/login`` with bad credentials is also a
401, but ``invalid_credentials``, not ``unauthorized``.

Behaviour behind the checks is tested elsewhere; here an allowed caller only has to get past
them (a 404 or 422 for an id or body that does not exist is fine).
"""

import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from enum import StrEnum
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import AsyncClient, Response
from sqlalchemy import Engine

from app.core.config import Settings
from app.main import create_app
from app.modules.auth.models import UserRole
from tests.auth_support import audit_rows
from tests.catalogue_support import bearer, create_actor, owner_lock_is_free, token_for
from tests.conftest import ClientFactory


class Access(StrEnum):
    PUBLIC = "public"  # no sign-in needed
    SIGNED_IN = "signed_in"  # any active user: OWNER or INVENTORY_STAFF
    OWNER = "owner"  # active OWNER only


API = "/api/v1"
MATRIX: dict[tuple[str, str], Access] = {
    ("GET", f"{API}/health"): Access.PUBLIC,
    ("GET", f"{API}/health/ready"): Access.PUBLIC,
    ("POST", f"{API}/auth/login"): Access.PUBLIC,
    ("GET", f"{API}/auth/me"): Access.SIGNED_IN,
    ("GET", f"{API}/settings/store"): Access.SIGNED_IN,
    ("GET", f"{API}/categories"): Access.SIGNED_IN,
    ("GET", f"{API}/categories/{{category_id}}"): Access.SIGNED_IN,
    ("POST", f"{API}/categories"): Access.OWNER,
    ("PATCH", f"{API}/categories/{{category_id}}"): Access.OWNER,
    ("GET", f"{API}/products"): Access.SIGNED_IN,
    ("GET", f"{API}/products/search"): Access.SIGNED_IN,
    ("GET", f"{API}/products/{{product_id}}"): Access.SIGNED_IN,
    ("POST", f"{API}/products"): Access.OWNER,
    ("PATCH", f"{API}/products/{{product_id}}"): Access.OWNER,
    ("POST", f"{API}/products/{{product_id}}/deactivate"): Access.OWNER,
    ("POST", f"{API}/products/{{product_id}}/reactivate"): Access.OWNER,
}
REFUSAL_CODES = {"unauthorized", "token_expired", "forbidden"}


def _operations(routes: list[Any], prefix: str = "") -> Iterator[tuple[str, str]]:
    """(method, full path) of every API operation, including routers FastAPI includes lazily."""
    for route in routes:
        if isinstance(route, APIRoute):
            for method in route.methods:
                yield method, prefix + route.path
        elif hasattr(route, "original_router"):
            included_prefix = route.include_context.prefix
            yield from _operations(route.original_router.routes, prefix + included_prefix)


def app_operations(app: FastAPI) -> set[tuple[str, str]]:
    return set(_operations(app.routes))


def differences(
    operations: set[tuple[str, str]], matrix: dict[tuple[str, str], Access]
) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """(routes missing from the matrix, matrix entries the app does not have)."""
    return operations - set(matrix), set(matrix) - operations


@pytest.fixture
async def make_app(
    make_settings: Callable[..., Settings],
) -> AsyncIterator[Callable[[], FastAPI]]:
    created: list[FastAPI] = []

    def _make() -> FastAPI:
        app = create_app(make_settings())
        created.append(app)
        return app

    yield _make
    for app in created:
        await app.state.database.dispose()


# --- The table matches the application -----------------------------------------------------


async def test_the_matrix_lists_exactly_the_applications_routes(
    make_app: Callable[[], FastAPI],
) -> None:
    app = make_app()
    operations = app_operations(app)

    missing, unexpected = differences(operations, MATRIX)

    # Guards the walk itself: it must find the documented operations, or this proves nothing.
    documented = {
        (method.upper(), path) for path, items in app.openapi()["paths"].items() for method in items
    }
    assert operations == documented
    assert missing == set(), f"routes without a permission decision: {sorted(missing)}"
    assert unexpected == set(), f"matrix entries the app does not have: {sorted(unexpected)}"


async def test_the_comparison_catches_a_missing_and_an_unexpected_route(
    make_app: Callable[[], FastAPI],
) -> None:
    app = make_app()

    @app.get(f"{API}/_unlisted")
    async def unlisted() -> dict[str, str]:  # pragma: no cover - never called
        return {}

    stale = MATRIX | {("DELETE", f"{API}/products/{{product_id}}"): Access.OWNER}

    missing, unexpected = differences(app_operations(app), stale)

    assert missing == {("GET", f"{API}/_unlisted")}
    assert unexpected == {("DELETE", f"{API}/products/{{product_id}}")}


# --- Every route against every caller ------------------------------------------------------


class Caller(StrEnum):
    ANONYMOUS = "anonymous"
    STAFF = "staff"
    OWNER = "owner"
    DEACTIVATED_OWNER = "deactivated_owner"


def expected_refusal(access: Access, caller: Caller) -> str | None:
    """The error code the checks must answer with, or None if the caller gets through."""
    if access is Access.PUBLIC:
        return None
    if caller in (Caller.ANONYMOUS, Caller.DEACTIVATED_OWNER):
        return "unauthorized"
    if access is Access.OWNER and caller is Caller.STAFF:
        return "forbidden"
    return None


def _url(path: str) -> str:
    url = path.replace("{category_id}", str(uuid.uuid4())).replace(
        "{product_id}", str(uuid.uuid4())
    )
    return f"{url}?q=x" if url.endswith("/products/search") else url


@pytest.fixture
async def callers(
    make_client: ClientFactory, data_engine: Engine
) -> tuple[AsyncClient, dict[Caller, dict[str, str]]]:
    app, client = await make_client()
    settings = app.state.settings
    staff = create_actor(data_engine, role=UserRole.INVENTORY_STAFF)
    owner = create_actor(data_engine)
    deactivated = create_actor(data_engine, is_active=False)
    return client, {
        Caller.ANONYMOUS: {},
        Caller.STAFF: bearer(token_for(staff, UserRole.INVENTORY_STAFF, settings)),
        Caller.OWNER: bearer(token_for(owner, UserRole.OWNER, settings)),
        Caller.DEACTIVATED_OWNER: bearer(token_for(deactivated, UserRole.OWNER, settings)),
    }


def _code(response: Response) -> str | None:
    if response.status_code < 400:
        return None
    return response.json()["error"]["code"]


@pytest.mark.parametrize("caller", list(Caller))
@pytest.mark.parametrize(("method", "path"), sorted(MATRIX), ids=lambda value: str(value))
async def test_every_route_admits_exactly_the_callers_the_matrix_allows(
    callers: tuple[AsyncClient, dict[Caller, dict[str, str]]],
    data_engine: Engine,
    method: str,
    path: str,
    caller: Caller,
) -> None:
    client, headers = callers
    refusal = expected_refusal(MATRIX[(method, path)], caller)

    response = await client.request(method, _url(path), headers=headers[caller])

    if refusal is None:
        assert _code(response) not in REFUSAL_CODES, response.text
        assert response.status_code < 500, response.text
    else:
        assert response.status_code == (403 if refusal == "forbidden" else 401), response.text
        assert _code(response) == refusal
        assert audit_rows(data_engine) == []  # a refused call changes nothing
    assert owner_lock_is_free(data_engine)
