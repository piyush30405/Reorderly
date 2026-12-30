"""Product races on real PostgreSQL (M8.3; Phase 2 specification 5.4, 5.5, 7 and 12.1 C15).

Each test forces the order of events by holding a lock the requests need (the owner lock or
the product row) on a separate connection, waits until PostgreSQL shows the requests blocked
on it, and then releases it. No sleeps decide the order.
"""

import asyncio
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import Connection, Engine, text

from app.core.locks import OWNER_LOCK_CLASS, OWNER_LOCK_KEY
from app.modules.auth.models import UserRole
from app.modules.products import service
from tests.auth_support import audit_rows, wait_for_lock_waiters
from tests.catalogue_support import (
    bearer,
    category_id,
    create_actor,
    create_product,
    holding_owner_lock,
    owner_lock_is_free,
    set_user,
    token_for,
)
from tests.conftest import ClientFactory

API = "/api/v1/products"
SHARED_WAIT = "pg_advisory_xact_lock_shared"
EXCLUSIVE_WAIT = "pg_advisory_xact_lock("
ROW_WAIT = "FOR UPDATE"


@pytest.fixture(autouse=True)
def _long_lock_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    # Longer than any wait in these tests; the timeout tests shorten it again.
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


@contextmanager
def holding_product_row(engine: Engine, product_id: uuid.UUID) -> Iterator[Connection]:
    """An open transaction holding the product's row lock, as a concurrent change would."""
    conn = engine.connect()
    try:
        transaction = conn.begin()
        conn.execute(text("SELECT id FROM products WHERE id = :id FOR UPDATE"), {"id": product_id})
        yield conn
        if transaction.is_active:
            transaction.rollback()
    finally:
        conn.close()


def new_product(engine: Engine, **overrides: Any) -> dict[str, Any]:
    return {
        "category_id": str(category_id(engine, "Dairy")),
        "sku": "MILK-1L",
        "name": "Milk 1 L",
        "unit": "PIECE",
        "selling_price": "60.00",
        "cost_price": "50.00",
    } | overrides


def product(engine: Engine, product_id: uuid.UUID) -> dict[str, Any]:
    with engine.connect() as conn:
        return (
            conn.execute(
                text("SELECT sku, name, is_active, updated_at FROM products WHERE id = :id"),
                {"id": product_id},
            )
            .one()
            ._asdict()
        )


def product_ids(engine: Engine) -> list[uuid.UUID]:
    with engine.connect() as conn:
        return list(conn.execute(text("SELECT id FROM products ORDER BY created_at")).scalars())


def role_of(engine: Engine, user_id: uuid.UUID) -> str:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT role FROM users WHERE id = :id"), {"id": user_id}
        ).scalar_one()


def product_actions(engine: Engine) -> list[str]:
    return [row["action"] for row in audit_rows(engine) if row["entity_type"] == "product"]


def assert_error(response: Response, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    error = response.json()["error"]
    assert error["code"] == code
    return error


# --- C15: an owner edits a product while another owner demotes them -------------------------------


async def test_c15a_the_edit_commits_first_and_the_demotion_waits_for_it(
    api: Api, data_engine: Engine
) -> None:
    target = create_product(data_engine)

    def demote() -> None:
        # B's demotion needs the owner lock exclusively, so it waits behind A's shared one.
        with data_engine.connect() as conn, conn.begin():
            conn.execute(
                text("SELECT pg_advisory_xact_lock(:lock_class, :lock_key)"),
                {"lock_class": OWNER_LOCK_CLASS, "lock_key": OWNER_LOCK_KEY},
            )
            set_user(conn, api.owner_id, role=UserRole.INVENTORY_STAFF)

    with holding_product_row(data_engine, target):
        edit = asyncio.create_task(
            api.client.patch(f"{API}/{target}", json={"name": "Renamed"}, headers=api.owner)
        )
        # The edit holds the shared owner lock and waits for the row.
        await wait_for_lock_waiters(data_engine, 1, ROW_WAIT)
        demotion = asyncio.create_task(asyncio.to_thread(demote))
        await wait_for_lock_waiters(data_engine, 1, EXCLUSIVE_WAIT)
    response = await edit
    await demotion

    assert response.status_code == 200, response.text
    assert product(data_engine, target)["name"] == "Renamed"
    assert role_of(data_engine, api.owner_id) == UserRole.INVENTORY_STAFF
    assert product_actions(data_engine) == ["product.updated"]


async def test_c15b_the_demotion_commits_first_and_the_edit_is_refused(
    api: Api, data_engine: Engine
) -> None:
    target = create_product(data_engine)
    before = product(data_engine, target)

    with holding_owner_lock(data_engine, exclusive=True) as holder:
        edit = asyncio.create_task(
            api.client.patch(f"{API}/{target}", json={"name": "Renamed"}, headers=api.owner)
        )
        await wait_for_lock_waiters(data_engine, 1, SHARED_WAIT)
        set_user(holder, api.owner_id, role=UserRole.INVENTORY_STAFF)
        holder.commit()
        response = await edit

    assert_error(response, 403, "forbidden")
    assert product(data_engine, target) == before
    assert product_actions(data_engine) == []
    assert owner_lock_is_free(data_engine)


@pytest.mark.parametrize("change", ["create", "edit", "deactivate", "reactivate"])
async def test_an_owner_deactivated_while_waiting_changes_nothing(
    api: Api, data_engine: Engine, change: str
) -> None:
    target = create_product(data_engine, is_active=change != "reactivate")
    before = product(data_engine, target)
    if change == "create":
        call = api.client.post(API, json=new_product(data_engine, sku="NEW-1"), headers=api.owner)
    elif change == "edit":
        call = api.client.patch(f"{API}/{target}", json={"name": "Renamed"}, headers=api.owner)
    else:
        call = api.client.post(f"{API}/{target}/{change}", headers=api.owner)

    with holding_owner_lock(data_engine, exclusive=True) as holder:
        request = asyncio.create_task(call)
        await wait_for_lock_waiters(data_engine, 1, SHARED_WAIT)
        set_user(holder, api.owner_id, is_active=False)
        holder.commit()
        response = await request

    assert_error(response, 401, "unauthorized")
    assert product_ids(data_engine) == [target]
    assert product(data_engine, target) == before
    assert product_actions(data_engine) == []


# --- Simultaneous changes ------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["deactivate", "reactivate"])
async def test_simultaneous_identical_transitions_change_state_once(
    api: Api, data_engine: Engine, action: str
) -> None:
    target = create_product(data_engine, is_active=action == "deactivate")  # one change to make

    with holding_product_row(data_engine, target):
        requests = [
            asyncio.create_task(api.client.post(f"{API}/{target}/{action}", headers=api.owner))
            for _ in range(2)
        ]
        await wait_for_lock_waiters(data_engine, 2, ROW_WAIT)
    responses = await asyncio.gather(*requests)

    assert [r.status_code for r in responses] == [200, 200]
    assert product(data_engine, target)["is_active"] is (action == "reactivate")
    assert product_actions(data_engine) == [f"product.{action}d"]


async def test_simultaneous_creates_with_one_sku_give_one_201_and_a_409_naming_it(
    api: Api, data_engine: Engine
) -> None:
    with holding_owner_lock(data_engine, exclusive=True):
        requests = [
            asyncio.create_task(
                api.client.post(
                    API, json=new_product(data_engine, sku=sku, name=name), headers=api.owner
                )
            )
            for sku, name in (("MILK-1L", "First"), ("milk-1l", "Second"))
        ]
        await wait_for_lock_waiters(data_engine, 2, SHARED_WAIT)
    responses = await asyncio.gather(*requests)

    assert Counter(r.status_code for r in responses) == {201: 1, 409: 1}
    [winner] = [r for r in responses if r.status_code == 201]
    [loser] = [r for r in responses if r.status_code == 409]
    error = assert_error(loser, 409, "sku_conflict")
    assert error["details"] == {"field": "sku", "product_id": winner.json()["id"]}
    assert [str(pid) for pid in product_ids(data_engine)] == [winner.json()["id"]]
    assert product_actions(data_engine) == ["product.created"]


async def test_simultaneous_edits_to_one_sku_give_one_200_and_a_409_naming_it(
    api: Api, data_engine: Engine
) -> None:
    first = create_product(data_engine, sku="A-1")
    second = create_product(data_engine, sku="B-1")

    with holding_owner_lock(data_engine, exclusive=True):
        requests = [
            asyncio.create_task(
                api.client.patch(f"{API}/{pid}", json={"sku": "SHARED-1"}, headers=api.owner)
            )
            for pid in (first, second)
        ]
        await wait_for_lock_waiters(data_engine, 2, SHARED_WAIT)
    responses = await asyncio.gather(*requests)

    assert Counter(r.status_code for r in responses) == {200: 1, 409: 1}
    [winner] = [r for r in responses if r.status_code == 200]
    [loser] = [r for r in responses if r.status_code == 409]
    error = assert_error(loser, 409, "sku_conflict")
    assert error["details"]["product_id"] == winner.json()["id"]
    assert sorted(product(data_engine, pid)["sku"] for pid in (first, second)) == sorted(
        ["SHARED-1", "B-1" if winner.json()["id"] == str(first) else "A-1"]
    )
    assert product_actions(data_engine) == ["product.updated"]


async def test_a_sku_holder_that_moves_away_before_the_lookup_gives_a_503(
    api: Api, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    holder = create_product(data_engine, sku="MILK-1L")
    original = service.is_sku_conflict

    def holder_renamed_in_between(exc: Any) -> bool:
        # Between the failed insert's rollback and the lookup, the holder's SKU changes.
        with data_engine.begin() as conn:
            conn.execute(text("UPDATE products SET sku = 'MOVED-1' WHERE id = :id"), {"id": holder})
        return original(exc)

    monkeypatch.setattr(service, "is_sku_conflict", holder_renamed_in_between)

    response = await api.client.post(API, json=new_product(data_engine), headers=api.owner)

    assert_error(response, 503, "service_unavailable")
    assert response.headers["Retry-After"] == "1"
    assert product_ids(data_engine) == [holder]
    assert product_actions(data_engine) == []


# --- The owner re-check and lock timeouts --------------------------------------------------------


@pytest.fixture
def recheck_calls(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Counts calls of the owner re-check made by the product service (and their mode)."""
    calls: list[bool] = []
    original = service.lock_and_recheck_owner

    async def counting(session: Any, actor_id: uuid.UUID, *, exclusive: bool = False) -> None:
        calls.append(exclusive)
        await original(session, actor_id, exclusive=exclusive)

    monkeypatch.setattr(service, "lock_and_recheck_owner", counting)
    return calls


@pytest.mark.parametrize(
    ("method", "path", "body", "expected"),
    [
        ("GET", "/{id}", None, 200),
        ("POST", "", "create", 201),
        ("PATCH", "/{id}", {"name": "Renamed"}, 200),
        ("PATCH", "/{id}", {"name": "Milk 1 L"}, 200),  # no change
        ("POST", "/{id}/deactivate", None, 200),
        ("POST", "/{id}/reactivate", None, 200),  # already active: no change
    ],
    ids=["view", "create", "edit", "edit_without_change", "deactivate", "reactivate_no_op"],
)
async def test_each_change_rechecks_the_owner_exactly_once_in_shared_mode(
    api: Api,
    data_engine: Engine,
    recheck_calls: list[bool],
    method: str,
    path: str,
    body: Any,
    expected: int,
) -> None:
    target = create_product(data_engine)
    if body == "create":
        body = new_product(data_engine, sku="NEW-1")

    response = await api.client.request(
        method, API + path.format(id=target), json=body, headers=api.owner
    )

    assert response.status_code == expected, response.text
    assert recheck_calls == ([] if method == "GET" else [False])


@pytest.mark.parametrize(
    ("held", "change"),
    [
        ("owner_lock", "create"),
        ("owner_lock", "edit"),
        ("owner_lock", "deactivate"),
        # A create locks no existing product row, so it has no row-lock case.
        ("product_row", "edit"),
        ("product_row", "deactivate"),
    ],
)
async def test_a_lock_timeout_is_a_503_that_changes_nothing(
    api: Api, data_engine: Engine, monkeypatch: pytest.MonkeyPatch, held: str, change: str
) -> None:
    monkeypatch.setattr("app.core.locks.LOCK_TIMEOUT", "200ms")
    target = create_product(data_engine)
    before = product(data_engine, target)
    if change == "create":
        call = api.client.post(API, json=new_product(data_engine, sku="NEW-1"), headers=api.owner)
    elif change == "edit":
        call = api.client.patch(f"{API}/{target}", json={"name": "Renamed"}, headers=api.owner)
    else:
        call = api.client.post(f"{API}/{target}/deactivate", headers=api.owner)

    lock = (
        holding_owner_lock(data_engine, exclusive=True)
        if held == "owner_lock"
        else holding_product_row(data_engine, target)
    )
    with lock:
        response = await call

    assert_error(response, 503, "service_unavailable")
    assert response.headers["Retry-After"] == "1"
    assert product_ids(data_engine) == [target]
    assert product(data_engine, target) == before
    assert product_actions(data_engine) == []
