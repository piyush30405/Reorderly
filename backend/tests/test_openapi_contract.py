"""The OpenAPI document for the catalogue and store-settings routes (M8.5; ADR 0005; Phase 2
specification section 4).

Every catalogue and settings operation documents the error statuses it can really return, in
the standard ``{error: {code, message, details}}`` envelope (``ErrorResponse``), never FastAPI's
default validation-error schema, and its success schema. Health and auth routes are outside the
catalogue and keep their own documentation.
"""

import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from app.core.config import Settings
from app.main import create_app
from tests.test_permission_matrix import API, MATRIX, Access

ERROR_REF = "#/components/schemas/ErrorResponse"
CATALOGUE_PREFIXES = (f"{API}/categories", f"{API}/products", f"{API}/settings")
CATALOGUE = sorted(key for key in MATRIX if key[1].startswith(CATALOGUE_PREFIXES))
# Operations that take no path, query or body input, so cannot fail validation.
NO_INPUT = {("GET", f"{API}/categories"), ("GET", f"{API}/settings/store")}
# Operations that can collide with another row's unique value.
CONFLICTS = {
    ("POST", f"{API}/categories"),
    ("PATCH", f"{API}/categories/{{category_id}}"),
    ("POST", f"{API}/products"),
    ("PATCH", f"{API}/products/{{product_id}}"),
}
SUCCESS_SCHEMAS = {
    ("GET", f"{API}/categories"): "CategoryRead",
    ("GET", f"{API}/categories/{{category_id}}"): "CategoryRead",
    ("POST", f"{API}/categories"): "CategoryRead",
    ("PATCH", f"{API}/categories/{{category_id}}"): "CategoryRead",
    ("GET", f"{API}/products"): "Page_ProductRead_",
    ("GET", f"{API}/products/search"): "Page_ProductRead_",
    ("GET", f"{API}/products/{{product_id}}"): "ProductRead",
    ("POST", f"{API}/products"): "ProductRead",
    ("PATCH", f"{API}/products/{{product_id}}"): "ProductRead",
    ("POST", f"{API}/products/{{product_id}}/deactivate"): "ProductRead",
    ("POST", f"{API}/products/{{product_id}}/reactivate"): "ProductRead",
    ("GET", f"{API}/settings/store"): "StoreSettings",
}


@pytest.fixture
async def openapi(make_settings: Callable[..., Settings]) -> AsyncIterator[dict[str, Any]]:
    app = create_app(make_settings())
    yield app.openapi()
    await app.state.database.dispose()


def operation(document: dict[str, Any], method: str, path: str) -> dict[str, Any]:
    return document["paths"][path][method.lower()]


def expected_errors(method: str, path: str) -> set[str]:
    errors = {"401"}
    if MATRIX[(method, path)] is Access.OWNER:
        errors |= {"403", "503"}
    if "{" in path:
        errors.add("404")
    if (method, path) not in NO_INPUT:
        errors.add("422")
    if (method, path) in CONFLICTS:
        errors.add("409")
    return errors


def test_the_catalogue_list_covers_every_catalogue_route() -> None:
    assert len(CATALOGUE) == 12
    assert set(SUCCESS_SCHEMAS) == set(CATALOGUE)


@pytest.mark.parametrize(("method", "path"), CATALOGUE, ids=lambda value: str(value))
async def test_each_operation_documents_exactly_its_error_statuses(
    openapi: dict[str, Any], method: str, path: str
) -> None:
    responses = operation(openapi, method, path)["responses"]

    documented = {status for status in responses if status.startswith(("4", "5"))}

    assert documented == expected_errors(method, path)


@pytest.mark.parametrize(("method", "path"), CATALOGUE, ids=lambda value: str(value))
async def test_every_documented_error_uses_the_error_envelope(
    openapi: dict[str, Any], method: str, path: str
) -> None:
    responses = operation(openapi, method, path)["responses"]

    for status, response in responses.items():
        if status.startswith(("4", "5")):
            schema = response["content"]["application/json"]["schema"]
            assert schema == {"$ref": ERROR_REF}, (status, schema)
            assert response["description"], status
    assert "HTTPValidationError" not in json.dumps(responses)


@pytest.mark.parametrize(("method", "path"), CATALOGUE, ids=lambda value: str(value))
async def test_each_operation_documents_its_success_schema(
    openapi: dict[str, Any], method: str, path: str
) -> None:
    responses = operation(openapi, method, path)["responses"]
    success = (
        "201" if method == "POST" and path in (f"{API}/categories", f"{API}/products") else "200"
    )

    schema = json.dumps(responses[success]["content"]["application/json"]["schema"])

    assert f'#/components/schemas/{SUCCESS_SCHEMAS[(method, path)]}"' in schema


async def test_the_error_envelope_schema_is_the_shape_the_api_sends(
    openapi: dict[str, Any],
) -> None:
    schemas = openapi["components"]["schemas"]

    assert schemas["ErrorResponse"]["required"] == ["error"]
    assert set(schemas["ErrorBody"]["properties"]) == {"code", "message", "details"}
    assert set(schemas["ErrorBody"]["required"]) == {"code", "message"}
