"""Product API behaviour on real PostgreSQL (M8.3; Phase 2 specification sections 4 and 7;
ADR 0007, ADR 0008; M8 plan decisions D5, D6).

Audit rows are tested in ``test_catalogue_audit.py`` and races in
``test_catalogue_concurrency.py``. Listing and search are M8.4.
"""

import json
import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import Engine, text

from app.modules.auth.models import UserRole
from tests.catalogue_support import (
    bearer,
    category_id,
    create_actor,
    create_product,
    token_for,
)
from tests.conftest import ClientFactory

API = "/api/v1/products"
READ_FIELDS = {
    "id",
    "sku",
    "name",
    "description",
    "unit",
    "selling_price",
    "cost_price",
    "reorder_level",
    "is_active",
    "category",
    "created_at",
    "updated_at",
}
JWT_SHAPED = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.c2lnbmF0dXJlLXZhbHVl"


@pytest.fixture(autouse=True)
def _long_lock_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.core.locks.LOCK_TIMEOUT", "30s")


@dataclass(frozen=True)
class Api:
    client: AsyncClient
    owner: dict[str, str]
    staff: dict[str, str]


@pytest.fixture
async def api(make_client: ClientFactory, data_engine: Engine) -> Api:
    app, client = await make_client()
    settings = app.state.settings
    owner_id = create_actor(data_engine)
    staff_id = create_actor(data_engine, role=UserRole.INVENTORY_STAFF)
    return Api(
        client=client,
        owner=bearer(token_for(owner_id, UserRole.OWNER, settings)),
        staff=bearer(token_for(staff_id, UserRole.INVENTORY_STAFF, settings)),
    )


def new_product(engine: Engine, **overrides: Any) -> dict[str, Any]:
    """A valid create body for the Dairy category."""
    return {
        "category_id": str(category_id(engine, "Dairy")),
        "sku": "MILK-1L",
        "name": "Milk 1 L",
        "unit": "PIECE",
        "selling_price": "60.00",
        "cost_price": "50.00",
    } | overrides


def stored(engine: Engine, product_id: uuid.UUID) -> dict[str, Any]:
    with engine.connect() as conn:
        return (
            conn.execute(
                text(
                    "SELECT category_id, sku, name, description, unit, selling_price::text, "
                    "cost_price::text, reorder_level::text, is_active, updated_at "
                    "FROM products WHERE id = :id"
                ),
                {"id": product_id},
            )
            .one()
            ._asdict()
        )


def product_count(engine: Engine) -> int:
    with engine.connect() as conn:
        return conn.execute(text("SELECT count(*) FROM products")).scalar_one()


def product_audit_count(engine: Engine) -> int:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT count(*) FROM audit_logs WHERE entity_type = 'product'")
        ).scalar_one()


def assert_error(response: Response, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    error = response.json()["error"]
    assert error["code"] == code, response.text
    return error


def raw_body(body: dict[str, Any], field: str, literal: str) -> str:
    """``body`` as JSON with ``field`` set to a raw JSON literal (for NaN, 1e400 and so on)."""
    rest = json.dumps({key: value for key, value in body.items() if key != field})
    separator = ", " if len(rest) > 2 else ""
    return f'{rest[:-1]}{separator}"{field}": {literal}}}'


# --- Creating ----------------------------------------------------------------------------------


async def test_an_owner_creates_a_product(api: Api, data_engine: Engine) -> None:
    dairy = category_id(data_engine, "Dairy")
    response = await api.client.post(
        API,
        json=new_product(
            data_engine,
            sku=" milk-1l ",
            name="  Milk 1 L  ",
            description="Full cream",
            unit="KG",
            selling_price=12.5,
            cost_price="10",
            reorder_level="0.75",
        ),
        headers=api.owner,
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body) == READ_FIELDS
    assert body | {"id": None, "created_at": None, "updated_at": None} == {
        "id": None,
        "sku": "MILK-1L",
        "name": "Milk 1 L",
        "description": "Full cream",
        "unit": "KG",
        "selling_price": "12.50",
        "cost_price": "10.00",
        "reorder_level": "0.750",
        "is_active": True,
        "category": {"id": str(dairy), "name": "Dairy"},
        "created_at": None,
        "updated_at": None,
    }
    row = stored(data_engine, uuid.UUID(body["id"]))
    assert (row["sku"], row["selling_price"], row["reorder_level"]) == ("MILK-1L", "12.50", "0.750")


async def test_optional_fields_default(api: Api, data_engine: Engine) -> None:
    response = await api.client.post(API, json=new_product(data_engine), headers=api.owner)

    assert response.status_code == 201, response.text
    assert response.json()["description"] is None
    assert response.json()["reorder_level"] == "0.000"


@pytest.mark.parametrize("sku", ["MILK-1L", "milk-1l", "  Milk-1L "])
@pytest.mark.parametrize("existing_active", [True, False], ids=["active", "inactive"])
async def test_a_reserved_sku_is_a_conflict_naming_the_holder(
    api: Api, data_engine: Engine, sku: str, existing_active: bool
) -> None:
    holder = create_product(data_engine, sku="MILK-1L", is_active=existing_active)

    response = await api.client.post(
        API, json=new_product(data_engine, sku=sku, name="Another"), headers=api.owner
    )

    error = assert_error(response, 409, "sku_conflict")
    assert error["details"] == {"field": "sku", "product_id": str(holder)}
    assert product_count(data_engine) == 1


async def test_an_unknown_category_is_category_not_found(api: Api, data_engine: Engine) -> None:
    response = await api.client.post(
        API, json=new_product(data_engine, category_id=str(uuid.uuid4())), headers=api.owner
    )

    error = assert_error(response, 422, "category_not_found")
    assert error["details"] == {"field": "category_id"}
    assert product_count(data_engine) == 0


INVALID_FIELDS: list[tuple[str, str, Any]] = [
    ("malformed_category", "category_id", "not-a-uuid"),
    ("null_category", "category_id", None),
    ("sku_non_ascii", "sku", "STRAßE"),
    ("sku_with_space", "sku", "MILK 1L"),
    ("sku_too_long", "sku", "A" * 65),
    ("sku_blank", "sku", "   "),
    ("name_blank", "name", "  "),
    ("name_too_long", "name", "x" * 201),
    ("name_credential", "name", f"a {JWT_SHAPED}"),
    ("description_too_long", "description", "x" * 1001),
    ("description_credential", "description", JWT_SHAPED),
    ("description_nul", "description", "a\x00b"),
    ("unknown_unit", "unit", "TONNE"),
    ("lower_case_unit", "unit", "kg"),
    ("price_as_bool", "selling_price", True),
    ("is_active", "is_active", False),
    ("id", "id", str(uuid.uuid4())),
]


@pytest.mark.parametrize(
    ("field", "value"),
    [(field, value) for _, field, value in INVALID_FIELDS],
    ids=[case for case, _, _ in INVALID_FIELDS],
)
async def test_invalid_fields_are_validation_errors_that_write_nothing(
    api: Api, data_engine: Engine, field: str, value: Any
) -> None:
    response = await api.client.post(
        API, json=new_product(data_engine, **{field: value}), headers=api.owner
    )

    assert_error(response, 422, "validation_error")
    assert JWT_SHAPED not in response.text
    assert product_count(data_engine) == 0


@pytest.mark.parametrize("missing", ["category_id", "sku", "name", "unit", "selling_price"])
async def test_required_fields_are_required(api: Api, data_engine: Engine, missing: str) -> None:
    body = new_product(data_engine)
    del body[missing]

    response = await api.client.post(API, json=body, headers=api.owner)

    assert_error(response, 422, "validation_error")


# --- Numbers (ADR 0007, ADR 0008; specification 12 "Numeric errors never become a 500") --------

# Raw JSON literals, as in test_numeric_contract.py: strings are quoted, numbers are not.
SCHEMA_REJECTS = ["NaN", "Infinity", "-Infinity", '"NaN"', '"Infinity"', '"-Infinity"', "1e400"]
VALIDATOR_REJECTS = [
    '"1e400"',
    '"1E+999999"',
    '"1e-400"',
    "1e-400",
    "12.340000000000000001",
    "-1",
    "10000000000",
    "1.0005",
]
NUMBER_FIELDS = {
    "selling_price": "invalid_price",
    "cost_price": "invalid_price",
    "reorder_level": "invalid_quantity",
}


@pytest.mark.parametrize("field", list(NUMBER_FIELDS))
@pytest.mark.parametrize(
    ("literal", "rejected_by"),
    [(value, "schema") for value in SCHEMA_REJECTS]
    + [(value, "validator") for value in VALIDATOR_REJECTS],
)
@pytest.mark.parametrize("method", ["POST", "PATCH"])
async def test_numeric_input_gets_its_documented_422_and_never_a_500(
    api: Api, data_engine: Engine, field: str, literal: str, rejected_by: str, method: str
) -> None:
    # KG allows 3 decimal places, so every reorder_level case here fails for its value alone.
    if method == "POST":
        url, body = API, new_product(data_engine, unit="KG")
    else:
        product = create_product(data_engine, unit="KG")
        url, body = f"{API}/{product}", {}

    response = await api.client.request(
        method,
        url,
        content=raw_body(body, field, literal),
        headers=api.owner | {"Content-Type": "application/json"},
    )

    code = "validation_error" if rejected_by == "schema" else NUMBER_FIELDS[field]
    error = assert_error(response, 422, code)
    if rejected_by == "validator":
        assert error["details"]["field"] == field
    assert product_count(data_engine) == (0 if method == "POST" else 1)
    assert product_audit_count(data_engine) == 0


@pytest.mark.parametrize(
    ("unit", "reorder_level", "accepted"),
    [
        ("PIECE", "2", True),
        ("PIECE", "1.5", False),
        ("PIECE", "2.0", True),
        ("KG", "0.750", True),
        ("KG", "0.7505", False),
        ("LITRE", "1.25", True),
        ("GRAM", "250.5", False),
    ],
)
async def test_reorder_level_follows_the_units_precision(
    api: Api, data_engine: Engine, unit: str, reorder_level: str, accepted: bool
) -> None:
    response = await api.client.post(
        API,
        json=new_product(data_engine, unit=unit, reorder_level=reorder_level),
        headers=api.owner,
    )

    if accepted:
        assert response.status_code == 201, response.text
    else:
        error = assert_error(response, 422, "invalid_quantity")
        assert error["details"]["field"] == "reorder_level"
        assert error["details"]["rule"] == "too_many_decimal_places"


async def test_over_precise_prices_are_refused_not_rounded(api: Api, data_engine: Engine) -> None:
    response = await api.client.post(
        API, json=new_product(data_engine, selling_price="1.005"), headers=api.owner
    )

    error = assert_error(response, 422, "invalid_price")
    assert error["details"] == {"field": "selling_price", "rule": "too_many_decimal_places"}


# --- Viewing -----------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["owner", "staff"])
@pytest.mark.parametrize("is_active", [True, False], ids=["active", "inactive"])
async def test_both_roles_view_any_product_including_cost_price(
    api: Api, data_engine: Engine, role: str, is_active: bool
) -> None:
    product = create_product(
        data_engine, category_id=category_id(data_engine, "Bakery"), is_active=is_active
    )

    response = await api.client.get(f"{API}/{product}", headers=getattr(api, role))

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == READ_FIELDS
    assert body["id"] == str(product)
    assert body["is_active"] is is_active
    assert body["cost_price"] == "50.00"  # D6: staff see it too
    assert body["category"]["name"] == "Bakery"


@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [
        ("GET", "", None),
        ("PATCH", "", {"name": "x"}),
        ("POST", "/deactivate", None),
        ("POST", "/reactivate", None),
    ],
    ids=["view", "edit", "deactivate", "reactivate"],
)
async def test_an_unknown_product_id_in_the_url_is_404(
    api: Api, method: str, suffix: str, body: dict[str, Any] | None
) -> None:
    missing = uuid.uuid4()

    response = await api.client.request(
        method, f"{API}/{missing}{suffix}", json=body, headers=api.owner
    )

    error = assert_error(response, 404, "not_found")
    assert error["message"] == "Product not found."
    assert str(missing) not in response.text


@pytest.mark.parametrize("suffix", ["", "/deactivate"])
async def test_a_malformed_product_id_is_a_validation_error(api: Api, suffix: str) -> None:
    method = "GET" if not suffix else "POST"

    response = await api.client.request(method, f"{API}/not-a-uuid{suffix}", headers=api.owner)

    assert_error(response, 422, "validation_error")


# --- Editing -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "column", "expected"),
    [
        ({"sku": " cheese-200g "}, "sku", "CHEESE-200G"),
        ({"name": " Toned milk "}, "name", "Toned milk"),
        ({"description": "Fresh"}, "description", "Fresh"),
        ({"selling_price": 61}, "selling_price", "61.00"),
        ({"cost_price": "49.5"}, "cost_price", "49.50"),
        ({"reorder_level": "12"}, "reorder_level", "12.000"),
        ({"unit": "PACK"}, "unit", "PACK"),
    ],
)
async def test_an_owner_edits_one_field(
    api: Api, data_engine: Engine, change: dict[str, Any], column: str, expected: Any
) -> None:
    product = create_product(data_engine)
    before = stored(data_engine, product)

    response = await api.client.patch(f"{API}/{product}", json=change, headers=api.owner)

    assert response.status_code == 200, response.text
    after = stored(data_engine, product)
    assert after[column] == expected
    assert response.json()[column] == expected
    untouched = set(before) - {column, "updated_at"}
    assert {key: after[key] for key in untouched} == {key: before[key] for key in untouched}
    assert after["updated_at"] > before["updated_at"]


async def test_an_owner_moves_a_product_to_another_category(api: Api, data_engine: Engine) -> None:
    product = create_product(data_engine)
    bakery = category_id(data_engine, "Bakery")

    response = await api.client.patch(
        f"{API}/{product}", json={"category_id": str(bakery)}, headers=api.owner
    )

    assert response.status_code == 200, response.text
    assert response.json()["category"] == {"id": str(bakery), "name": "Bakery"}
    assert stored(data_engine, product)["category_id"] == bakery


async def test_moving_to_an_unknown_category_is_category_not_found(
    api: Api, data_engine: Engine
) -> None:
    product = create_product(data_engine)
    before = stored(data_engine, product)

    response = await api.client.patch(
        f"{API}/{product}",
        json={"category_id": str(uuid.uuid4()), "name": "Renamed"},
        headers=api.owner,
    )

    assert_error(response, 422, "category_not_found")
    assert stored(data_engine, product) == before  # the rename rolled back too


async def test_null_clears_the_description(api: Api, data_engine: Engine) -> None:
    product = create_product(data_engine, description="Old note")

    response = await api.client.patch(
        f"{API}/{product}", json={"description": None}, headers=api.owner
    )

    assert response.status_code == 200, response.text
    assert stored(data_engine, product)["description"] is None


async def test_a_unit_change_rechecks_the_stored_reorder_level(
    api: Api, data_engine: Engine
) -> None:
    product = create_product(data_engine, unit="KG", reorder_level="0.750")
    before = stored(data_engine, product)

    refused = await api.client.patch(f"{API}/{product}", json={"unit": "PIECE"}, headers=api.owner)
    accepted = await api.client.patch(
        f"{API}/{product}", json={"unit": "PIECE", "reorder_level": 2}, headers=api.owner
    )

    error = assert_error(refused, 422, "invalid_quantity")
    assert error["details"]["field"] == "reorder_level"
    assert error["details"]["unit"] == "PIECE"
    assert accepted.status_code == 200, accepted.text
    after = stored(data_engine, product)
    assert (before["unit"], after["unit"], after["reorder_level"]) == ("KG", "PIECE", "2.000")


async def test_a_sku_taken_by_another_product_is_a_conflict(api: Api, data_engine: Engine) -> None:
    holder = create_product(data_engine, sku="BREAD-400G", is_active=False)
    product = create_product(data_engine)
    before = stored(data_engine, product)

    response = await api.client.patch(
        f"{API}/{product}", json={"sku": "bread-400g", "name": "Renamed"}, headers=api.owner
    )

    error = assert_error(response, 409, "sku_conflict")
    assert error["details"] == {"field": "sku", "product_id": str(holder)}
    assert stored(data_engine, product) == before


async def test_keeping_its_own_sku_is_not_a_conflict(api: Api, data_engine: Engine) -> None:
    product = create_product(data_engine)

    response = await api.client.patch(
        f"{API}/{product}", json={"sku": "milk-1l", "name": "Renamed"}, headers=api.owner
    )

    assert response.status_code == 200, response.text
    assert stored(data_engine, product)["name"] == "Renamed"


async def test_an_inactive_product_can_be_edited_and_stays_inactive(
    api: Api, data_engine: Engine
) -> None:
    product = create_product(data_engine, is_active=False)

    response = await api.client.patch(
        f"{API}/{product}", json={"name": "Corrected"}, headers=api.owner
    )

    assert response.status_code == 200, response.text
    assert response.json()["is_active"] is False
    assert stored(data_engine, product)["is_active"] is False


INVALID_PATCHES: list[tuple[str, dict[str, Any]]] = [
    ("empty_body", {}),
    ("null_sku", {"sku": None}),
    ("null_name", {"name": None}),
    ("null_unit", {"unit": None}),
    ("null_price", {"selling_price": None}),
    ("null_category", {"category_id": None}),
    ("null_reorder_level", {"reorder_level": None}),
    ("is_active", {"is_active": False}),
    ("bad_sku", {"sku": "MILK 1L"}),
    ("blank_name", {"name": " "}),
    ("unknown_field", {"barcode": "123"}),
]


@pytest.mark.parametrize(
    "body", [body for _, body in INVALID_PATCHES], ids=[case for case, _ in INVALID_PATCHES]
)
async def test_invalid_patches_are_validation_errors_that_write_nothing(
    api: Api, data_engine: Engine, body: dict[str, Any]
) -> None:
    product = create_product(data_engine)
    before = stored(data_engine, product)

    response = await api.client.patch(f"{API}/{product}", json=body, headers=api.owner)

    assert_error(response, 422, "validation_error")
    assert stored(data_engine, product) == before


# --- Deactivating and reactivating (specification 7) -------------------------------------------


@pytest.mark.parametrize(
    ("action", "starts_active", "ends_active"),
    [
        ("deactivate", True, False),
        ("deactivate", False, False),
        ("reactivate", False, True),
        ("reactivate", True, True),
    ],
    ids=["deactivate_active", "deactivate_inactive", "reactivate_inactive", "reactivate_active"],
)
@pytest.mark.parametrize(
    "request_body",
    [None, {}, {"reason": "Supplier discontinued it"}, {"reason": "   "}],
    ids=["no_body", "empty_object", "reason", "blank_reason"],
)
async def test_every_transition_row_returns_the_product_in_its_new_state(
    api: Api,
    data_engine: Engine,
    action: str,
    starts_active: bool,
    ends_active: bool,
    request_body: dict[str, Any] | None,
) -> None:
    product = create_product(data_engine, is_active=starts_active)
    before = stored(data_engine, product)

    response = await api.client.post(
        f"{API}/{product}/{action}", json=request_body, headers=api.owner
    )

    assert response.status_code == 200, response.text
    assert response.json()["is_active"] is ends_active
    after = stored(data_engine, product)
    assert after["is_active"] is ends_active
    if starts_active == ends_active:
        assert after == before  # idempotent: nothing written, updated_at unchanged
    else:
        assert after["updated_at"] > before["updated_at"]


@pytest.mark.parametrize(
    "request_body",
    [
        {"reason": "x" * 501},
        {"reason": f"see {JWT_SHAPED}"},
        {"reason": 5},
        {"is_active": False},
        [],
    ],
    ids=["too_long", "credential", "not_text", "unknown_field", "not_an_object"],
)
async def test_an_invalid_transition_body_is_a_validation_error(
    api: Api, data_engine: Engine, request_body: Any
) -> None:
    product = create_product(data_engine)
    before = stored(data_engine, product)

    response = await api.client.post(
        f"{API}/{product}/deactivate", json=request_body, headers=api.owner
    )

    assert_error(response, 422, "validation_error")
    assert JWT_SHAPED not in response.text
    assert stored(data_engine, product) == before


async def test_a_deactivated_products_sku_stays_reserved(api: Api, data_engine: Engine) -> None:
    product = create_product(data_engine)
    deactivated = await api.client.post(f"{API}/{product}/deactivate", headers=api.owner)
    assert deactivated.status_code == 200, deactivated.text

    response = await api.client.post(API, json=new_product(data_engine), headers=api.owner)

    error = assert_error(response, 409, "sku_conflict")
    assert error["details"]["product_id"] == str(product)


# --- Who may call what -------------------------------------------------------------------------

ROUTES = [
    ("POST", ""),
    ("GET", "/{id}"),
    ("PATCH", "/{id}"),
    ("POST", "/{id}/deactivate"),
    ("POST", "/{id}/reactivate"),
]
ROUTE_IDS = ["create", "view", "edit", "deactivate", "reactivate"]


def _request_for(engine: Engine, method: str, path: str) -> tuple[uuid.UUID, str, Any]:
    """An existing product, and a valid request for the route that would change it."""
    product = create_product(engine, is_active=not path.endswith("reactivate"))
    body: Any = None
    if path == "":
        body = new_product(engine, sku="OTHER-1")
    elif method == "PATCH":
        body = {"name": "Renamed"}
    return product, API + path.format(id=product), body


@pytest.mark.parametrize(("method", "path"), ROUTES, ids=ROUTE_IDS)
async def test_every_product_route_needs_a_signed_in_user(
    api: Api, data_engine: Engine, method: str, path: str
) -> None:
    _, url, body = _request_for(data_engine, method, path)

    response = await api.client.request(method, url, json=body)

    assert_error(response, 401, "unauthorized")


@pytest.mark.parametrize(("method", "path"), ROUTES, ids=ROUTE_IDS)
async def test_staff_only_view_products(
    api: Api, data_engine: Engine, method: str, path: str
) -> None:
    product, url, body = _request_for(data_engine, method, path)
    before = stored(data_engine, product)

    response = await api.client.request(method, url, json=body, headers=api.staff)

    if method == "GET":
        assert response.status_code == 200, response.text
    else:
        assert_error(response, 403, "forbidden")
    assert product_count(data_engine) == 1
    assert stored(data_engine, product) == before
    assert product_audit_count(data_engine) == 0
