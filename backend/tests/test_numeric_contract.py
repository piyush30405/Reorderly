"""The documented error codes for numeric input (ADR 0008, specification sections 4 and 12).

A request schema with ``Decimal`` fields, parsed exactly (``DecimalJSONRoute``), whose route
then calls the shared validators, as the catalogue endpoints will:

* non-finite values, and number literals beyond the floating-point range such as ``1e400``,
  stop at the schema with 422 ``validation_error``;
* finite values that break a price or quantity rule, including strings such as ``"1e400"``,
  reach the validator and get 422 ``invalid_price`` / ``invalid_quantity``;
* nothing is rounded and nothing becomes a 500.
"""

from decimal import Decimal

import pytest
from fastapi import APIRouter, FastAPI
from pydantic import BaseModel

from app.core.json_body import DecimalJSONRoute
from app.shared.money import validate_price
from app.shared.quantities import QuantityUnit, validate_quantity
from tests.conftest import ClientFactory


class _Body(BaseModel):
    price: Decimal | None = None
    quantity: Decimal | None = None


def _add_routes(app: FastAPI) -> None:
    router = APIRouter(route_class=DecimalJSONRoute)

    @router.post("/numbers")
    async def numbers(body: _Body) -> dict[str, str]:
        result: dict[str, str] = {}
        if body.price is not None:
            result["price"] = str(validate_price(body.price, field="price"))
        if body.quantity is not None:
            result["quantity"] = str(
                validate_quantity(body.quantity, QuantityUnit.KG, allow_zero=True, field="quantity")
            )
        return result

    app.include_router(router, prefix="/_test")


# JSON literals: strings are quoted, numbers are not.
_SCHEMA_REJECTS = [
    "NaN",
    "Infinity",
    "-Infinity",
    '"NaN"',
    '"Infinity"',
    '"-Infinity"',
    '"sNaN"',
    "1e400",
    "-1e400",
]
_VALIDATOR_REJECTS = [
    '"1e400"',
    '"1E+999999"',
    '"1e-400"',
    "1e-400",
    "12.340000000000000001",  # float parsing would have rounded this to 12.34
    "-1",
    "10000000000",
]


@pytest.mark.parametrize("field", ["price", "quantity"])
@pytest.mark.parametrize(
    ("literal", "expected_code"),
    [(value, "validation_error") for value in _SCHEMA_REJECTS]
    + [(value, None) for value in _VALIDATOR_REJECTS],
)
async def test_numeric_error_codes(
    make_client: ClientFactory, field: str, literal: str, expected_code: str | None
) -> None:
    _, client = await make_client(configure=_add_routes)

    response = await client.post(
        "/_test/numbers",
        content=f'{{"{field}": {literal}}}',
        headers={"Content-Type": "application/json"},
    )

    expected_code = expected_code or f"invalid_{field}"
    assert response.status_code == 422
    assert response.json()["error"]["code"] == expected_code


@pytest.mark.parametrize(
    ("field", "literal", "expected_code"),
    [
        ("price", "1.005", "invalid_price"),
        ("quantity", "1.2345", "invalid_quantity"),
    ],
)
async def test_over_precise_numbers_are_rejected_not_rounded(
    make_client: ClientFactory, field: str, literal: str, expected_code: str
) -> None:
    _, client = await make_client(configure=_add_routes)

    response = await client.post(
        "/_test/numbers",
        content=f'{{"{field}": {literal}}}',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == expected_code


async def test_valid_numbers_are_accepted_at_their_scale(make_client: ClientFactory) -> None:
    _, client = await make_client(configure=_add_routes)

    response = await client.post(
        "/_test/numbers",
        content='{"price": 12.5, "quantity": "0.75"}',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 200
    assert response.json() == {"price": "12.50", "quantity": "0.750"}
