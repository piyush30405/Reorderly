"""Audit rows for product changes (M8.3; ADR 0006 A11; Phase 2 specification sections 5.5, 7
and 12 "Catalogue").

Every product change writes its audit row in the same transaction; updates record only the
changed fields; a request that changes nothing, or fails, records nothing.
"""

import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import Engine, text

from app.modules.auth.models import UserRole
from tests.auth_support import audit_rows
from tests.catalogue_support import (
    bearer,
    category_id,
    create_actor,
    create_product,
    owner_lock_is_free,
    token_for,
)
from tests.conftest import ClientFactory

API = "/api/v1/products"


@pytest.fixture(autouse=True)
def _long_lock_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.core.locks.LOCK_TIMEOUT", "30s")


@dataclass(frozen=True)
class Api:
    client: AsyncClient
    owner_id: uuid.UUID
    owner: dict[str, str]


@pytest.fixture
async def api(make_client: ClientFactory, data_engine: Engine) -> Api:
    app, client = await make_client()
    owner_id = create_actor(data_engine)
    return Api(
        client=client,
        owner_id=owner_id,
        owner=bearer(token_for(owner_id, UserRole.OWNER, app.state.settings)),
    )


def product_audits(engine: Engine) -> list[dict[str, Any]]:
    return [row for row in audit_rows(engine) if row["entity_type"] == "product"]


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


def entry(api: Api, action: str, product_id: uuid.UUID, **values: Any) -> dict[str, Any]:
    """The audit row expected for ``action`` by the test owner."""
    return {
        "action": action,
        "entity_type": "product",
        "entity_id": product_id,
        "user_id": api.owner_id,
        "old_values": values.get("old_values"),
        "new_values": values.get("new_values"),
        "reason": values.get("reason"),
    }


async def test_a_create_records_every_field_as_stored(api: Api, data_engine: Engine) -> None:
    dairy = category_id(data_engine, "Dairy")

    response = await api.client.post(
        API,
        json={
            "category_id": str(dairy),
            "sku": " paneer-200g ",
            "name": "Paneer 200 g",
            "unit": "KG",
            "selling_price": 12.5,
            "cost_price": "10",
            "reorder_level": "0.75",
        },
        headers=api.owner,
    )

    assert response.status_code == 201, response.text
    product = uuid.UUID(response.json()["id"])
    assert product_audits(data_engine) == [
        entry(
            api,
            "product.created",
            product,
            new_values={
                "category_id": str(dairy),
                "sku": "PANEER-200G",
                "name": "Paneer 200 g",
                "description": None,
                "unit": "KG",
                "selling_price": "12.50",
                "cost_price": "10.00",
                "reorder_level": "0.750",
                "is_active": True,
            },
        )
    ]


async def test_an_edit_records_only_the_fields_that_changed(api: Api, data_engine: Engine) -> None:
    product = create_product(data_engine, description="Old note")
    bakery = category_id(data_engine, "Bakery")
    dairy = category_id(data_engine, "Dairy")

    response = await api.client.patch(
        f"{API}/{product}",
        json={
            "name": "Milk 1 L",  # unchanged
            "sku": "milk-1l",  # unchanged once normalised
            "selling_price": "61",
            "cost_price": 50,  # unchanged: 50 == 50.00
            "description": None,
            "category_id": str(bakery),
        },
        headers=api.owner,
    )

    assert response.status_code == 200, response.text
    assert product_audits(data_engine) == [
        entry(
            api,
            "product.updated",
            product,
            old_values={
                "selling_price": "60.00",
                "description": "Old note",
                "category_id": str(dairy),
            },
            new_values={
                "selling_price": "61.00",
                "description": None,
                "category_id": str(bakery),
            },
        )
    ]


async def test_a_unit_change_records_the_unit_and_the_reorder_level(
    api: Api, data_engine: Engine
) -> None:
    product = create_product(data_engine, unit="KG", reorder_level="0.750")

    response = await api.client.patch(
        f"{API}/{product}", json={"unit": "PIECE", "reorder_level": "2"}, headers=api.owner
    )

    assert response.status_code == 200, response.text
    [audit] = product_audits(data_engine)
    assert audit["old_values"] == {"unit": "KG", "reorder_level": "0.750"}
    assert audit["new_values"] == {"unit": "PIECE", "reorder_level": "2.000"}  # as stored


@pytest.mark.parametrize(
    "body",
    [
        {"selling_price": 60},
        {"selling_price": "60.0", "cost_price": "50.00"},
        {"sku": " milk-1l "},
        {"reorder_level": "0"},
        {"unit": "PIECE", "name": "  Milk 1 L "},
        {"description": None},
    ],
    ids=["int_price", "rescaled_prices", "sku_case", "zero_reorder", "same_unit", "null_desc"],
)
async def test_an_edit_that_changes_nothing_records_and_writes_nothing(
    api: Api, data_engine: Engine, body: dict[str, Any]
) -> None:
    product = create_product(data_engine)
    before = stored(data_engine, product)

    response = await api.client.patch(f"{API}/{product}", json=body, headers=api.owner)

    assert response.status_code == 200, response.text
    assert stored(data_engine, product) == before  # updated_at included
    assert product_audits(data_engine) == []


@pytest.mark.parametrize(
    ("request_body", "reason"),
    [
        (None, None),
        ({}, None),
        ({"reason": "  Supplier stopped it  "}, "Supplier stopped it"),
        ({"reason": "   "}, None),
    ],
    ids=["no_body", "empty_object", "reason", "blank_reason"],
)
async def test_transitions_record_is_active_and_the_reason(
    api: Api, data_engine: Engine, request_body: dict[str, Any] | None, reason: str | None
) -> None:
    product = create_product(data_engine)

    off = await api.client.post(f"{API}/{product}/deactivate", json=request_body, headers=api.owner)
    on = await api.client.post(f"{API}/{product}/reactivate", json=request_body, headers=api.owner)

    assert (off.status_code, on.status_code) == (200, 200)
    assert product_audits(data_engine) == [
        entry(
            api,
            "product.deactivated",
            product,
            old_values={"is_active": True},
            new_values={"is_active": False},
            reason=reason,
        ),
        entry(
            api,
            "product.reactivated",
            product,
            old_values={"is_active": False},
            new_values={"is_active": True},
            reason=reason,
        ),
    ]


@pytest.mark.parametrize("action", ["deactivate", "reactivate"])
async def test_repeating_a_transition_records_nothing_more(
    api: Api, data_engine: Engine, action: str
) -> None:
    product = create_product(data_engine, is_active=action == "deactivate")  # first one changes it

    first = await api.client.post(f"{API}/{product}/{action}", headers=api.owner)
    second = await api.client.post(
        f"{API}/{product}/{action}", json={"reason": "again"}, headers=api.owner
    )

    assert (first.status_code, second.status_code) == (200, 200)
    assert [audit["action"] for audit in product_audits(data_engine)] == [f"product.{action}d"]


async def test_failed_requests_record_nothing(api: Api, data_engine: Engine) -> None:
    holder = create_product(data_engine, sku="TAKEN")
    product = create_product(data_engine)
    dairy = str(category_id(data_engine, "Dairy"))
    base = {"category_id": dairy, "name": "X", "unit": "PIECE", "selling_price": 1, "cost_price": 1}

    responses = [
        await api.client.post(API, json=base | {"sku": "taken"}, headers=api.owner),  # 409
        await api.client.post(
            API, json=base | {"sku": "NEW", "category_id": str(uuid.uuid4())}, headers=api.owner
        ),  # 422 category_not_found
        await api.client.post(
            API, json=base | {"sku": "NEW", "selling_price": -1}, headers=api.owner
        ),
        await api.client.patch(f"{API}/{product}", json={"sku": "TAKEN"}, headers=api.owner),
        await api.client.patch(
            f"{API}/{product}", json={"reorder_level": "0.5"}, headers=api.owner
        ),
        await api.client.post(f"{API}/{uuid.uuid4()}/deactivate", headers=api.owner),
    ]

    assert [r.status_code for r in responses] == [409, 422, 422, 409, 422, 404]
    assert product_audits(data_engine) == []
    assert holder != product


# --- One transaction: the change rolls back with a failed audit write --------------------------


@pytest.mark.parametrize("change", ["create", "edit", "deactivate", "reactivate"])
async def test_a_failed_audit_write_rolls_the_change_back(
    api: Api, data_engine: Engine, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    product = create_product(data_engine, is_active=change != "reactivate")
    before = stored(data_engine, product)

    async def failing_record(*_: Any, **__: Any) -> None:
        raise RuntimeError("audit write failed")

    monkeypatch.setattr("app.modules.audit.service.record", failing_record)

    if change == "create":
        body = {
            "category_id": str(category_id(data_engine, "Dairy")),
            "sku": "NEW-1",
            "name": "New",
            "unit": "PIECE",
            "selling_price": 1,
            "cost_price": 1,
        }
        response = await api.client.post(API, json=body, headers=api.owner)
    elif change == "edit":
        response = await api.client.patch(
            f"{API}/{product}", json={"name": "Renamed"}, headers=api.owner
        )
    else:
        response = await api.client.post(f"{API}/{product}/{change}", headers=api.owner)

    assert response.status_code == 500
    assert stored(data_engine, product) == before
    with data_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM products")).scalar_one() == 1
    assert owner_lock_is_free(data_engine)
