"""Category API on real PostgreSQL (M8.2; Phase 2 specification sections 4, 5.4, 5.5;
ADR 0006 A7, A11).

Concurrency tests force the order of events by holding the owner lock on a separate
connection and waiting until PostgreSQL shows the requests blocked on it. No sleeps decide
the order.
"""

import asyncio
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import Engine, text

from app.modules.auth.models import UserRole
from app.modules.products import categories
from tests.auth_support import audit_rows, wait_for_lock_waiters
from tests.catalogue_support import (
    SRS_DEFAULT_WINDOWS,
    bearer,
    category_id,
    create_actor,
    create_category,
    holding_owner_lock,
    owner_lock_is_free,
    set_user,
    token_for,
)
from tests.conftest import ClientFactory

API = "/api/v1/categories"
SHARED_WAIT = "pg_advisory_xact_lock_shared"
READ_FIELDS = {"id", "name", "expiry_warning_days", "created_at", "updated_at"}
JWT_SHAPED = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.c2lnbmF0dXJlLXZhbHVl"
ARGON2_SHAPED = "$argon2id$v=19$m=65536,t=3,p=4$c29tZXNhbHQ$c29tZWhhc2g"


@pytest.fixture(autouse=True)
def _long_lock_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    # Longer than any wait in these tests; the timeout test shortens it again.
    monkeypatch.setattr("app.core.locks.LOCK_TIMEOUT", "30s")


@dataclass(frozen=True)
class Api:
    client: AsyncClient
    owner_id: uuid.UUID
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
        owner_id=owner_id,
        owner=bearer(token_for(owner_id, UserRole.OWNER, settings)),
        staff=bearer(token_for(staff_id, UserRole.INVENTORY_STAFF, settings)),
    )


def stored(engine: Engine, cid: uuid.UUID) -> dict[str, Any] | None:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT name, expiry_warning_days, updated_at FROM product_categories "
                "WHERE id = :id"
            ),
            {"id": cid},
        ).one_or_none()
    return None if row is None else row._asdict()


def category_count(engine: Engine) -> int:
    with engine.connect() as conn:
        return conn.execute(text("SELECT count(*) FROM product_categories")).scalar_one()


def category_audits(engine: Engine) -> list[dict[str, Any]]:
    return [row for row in audit_rows(engine) if row["entity_type"] == "category"]


def assert_error(response: Response, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    body = response.json()
    assert body["error"]["code"] == code
    return body["error"]


def as_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    assert parsed.utcoffset() == timedelta(0), value
    return parsed


# --- Reading -----------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["owner", "staff"])
async def test_both_roles_list_every_category_in_name_then_id_order(
    api: Api, data_engine: Engine, role: str
) -> None:
    # Mixed case probes the database collation: the API must follow the database's own order.
    create_category(data_engine, "apples", 3)
    create_category(data_engine, "Zebra snacks", 30)

    response = await api.client.get(API, headers=getattr(api, role))

    assert response.status_code == 200
    items = response.json()
    with data_engine.connect() as conn:
        expected = [
            str(cid)
            for cid in conn.execute(
                text("SELECT id FROM product_categories ORDER BY name, id")
            ).scalars()
        ]
    assert [item["id"] for item in items] == expected
    assert {item["name"] for item in items} == {*SRS_DEFAULT_WINDOWS, "apples", "Zebra snacks"}
    for item in items:
        assert set(item) == READ_FIELDS
        as_utc(item["created_at"])
        as_utc(item["updated_at"])
    windows = {item["name"]: item["expiry_warning_days"] for item in items}
    assert {name: windows[name] for name in SRS_DEFAULT_WINDOWS} == SRS_DEFAULT_WINDOWS


async def test_an_empty_category_table_lists_as_an_empty_array(
    api: Api, data_engine: Engine
) -> None:
    # The next test's reset restores the seeded categories.
    with data_engine.begin() as conn:
        conn.execute(text("TRUNCATE product_categories CASCADE"))

    response = await api.client.get(API, headers=api.staff)

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize("role", ["owner", "staff"])
async def test_both_roles_view_one_category(api: Api, data_engine: Engine, role: str) -> None:
    cid = category_id(data_engine, "Frozen food")

    response = await api.client.get(f"{API}/{cid}", headers=getattr(api, role))

    assert response.status_code == 200
    body = response.json()
    assert set(body) == READ_FIELDS
    assert body["id"] == str(cid)
    assert body["name"] == "Frozen food"
    assert body["expiry_warning_days"] == 14


@pytest.mark.parametrize("method", ["GET", "PATCH"])
async def test_an_unknown_category_id_in_the_url_is_404_not_found(api: Api, method: str) -> None:
    missing = uuid.uuid4()
    body = {"name": "Anything"} if method == "PATCH" else None

    response = await api.client.request(method, f"{API}/{missing}", json=body, headers=api.owner)

    error = assert_error(response, 404, "not_found")
    assert error["message"] == "Category not found."
    assert str(missing) not in response.text


@pytest.mark.parametrize("method", ["GET", "PATCH"])
async def test_a_malformed_category_id_is_a_validation_error(api: Api, method: str) -> None:
    body = {"name": "Anything"} if method == "PATCH" else None

    response = await api.client.request(method, f"{API}/not-a-uuid", json=body, headers=api.owner)

    assert_error(response, 422, "validation_error")


# --- Who may call what -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "", None),
        ("GET", "/{cid}", None),
        ("POST", "", {"name": "Snacks", "expiry_warning_days": 7}),
        ("PATCH", "/{cid}", {"expiry_warning_days": 5}),
    ],
    ids=["list", "view", "create", "edit"],
)
async def test_every_category_route_needs_a_signed_in_user(
    api: Api, data_engine: Engine, method: str, path: str, body: dict[str, Any] | None
) -> None:
    cid = category_id(data_engine)

    response = await api.client.request(method, API + path.format(cid=cid), json=body)

    assert_error(response, 401, "unauthorized")


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "", {"name": "Snacks", "expiry_warning_days": 7}),
        ("PATCH", "/{cid}", {"expiry_warning_days": 5}),
    ],
    ids=["create", "edit"],
)
async def test_staff_cannot_change_categories(
    api: Api, data_engine: Engine, method: str, path: str, body: dict[str, Any]
) -> None:
    cid = category_id(data_engine)

    response = await api.client.request(
        method, API + path.format(cid=cid), json=body, headers=api.staff
    )

    assert_error(response, 403, "forbidden")
    assert category_count(data_engine) == len(SRS_DEFAULT_WINDOWS)
    assert stored(data_engine, cid)["expiry_warning_days"] == SRS_DEFAULT_WINDOWS["Dairy"]
    assert category_audits(data_engine) == []


# --- Creating ----------------------------------------------------------------------------------


async def test_an_owner_creates_a_category_with_its_audit_row(
    api: Api, data_engine: Engine
) -> None:
    response = await api.client.post(
        API, json={"name": "  Snacks  ", "expiry_warning_days": 10}, headers=api.owner
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body) == READ_FIELDS
    assert body["name"] == "Snacks"  # trimmed
    assert body["expiry_warning_days"] == 10
    cid = uuid.UUID(body["id"])
    assert stored(data_engine, cid) is not None
    assert as_utc(body["created_at"]) == as_utc(body["updated_at"])
    assert category_audits(data_engine) == [
        {
            "action": "category.created",
            "entity_type": "category",
            "entity_id": cid,
            "user_id": api.owner_id,
            "old_values": None,
            "new_values": {"name": "Snacks", "expiry_warning_days": 10},
            "reason": None,
        }
    ]
    assert owner_lock_is_free(data_engine)


@pytest.mark.parametrize("days", [0, 365])
async def test_warning_days_at_the_limits_are_accepted(api: Api, days: int) -> None:
    response = await api.client.post(
        API, json={"name": "x" * 80, "expiry_warning_days": days}, headers=api.owner
    )

    assert response.status_code == 201, response.text
    assert response.json()["expiry_warning_days"] == days


@pytest.mark.parametrize("name", ["Dairy", "dairy", "DAIRY", "  dAiRy "])
async def test_a_name_already_used_ignoring_case_is_a_conflict(
    api: Api, data_engine: Engine, name: str
) -> None:
    response = await api.client.post(
        API, json={"name": name, "expiry_warning_days": 3}, headers=api.owner
    )

    error = assert_error(response, 409, "category_name_conflict")
    assert error["details"] == {"field": "name"}
    assert category_count(data_engine) == len(SRS_DEFAULT_WINDOWS)
    assert category_audits(data_engine) == []
    assert owner_lock_is_free(data_engine)


INVALID_CREATES: list[tuple[str, dict[str, Any]]] = [
    ("empty_name", {"name": "", "expiry_warning_days": 7}),
    ("blank_name", {"name": "   ", "expiry_warning_days": 7}),
    ("long_name", {"name": "x" * 81, "expiry_warning_days": 7}),
    ("nul_in_name", {"name": "Snacks\x00", "expiry_warning_days": 7}),
    ("jwt_shaped_name", {"name": f"a {JWT_SHAPED}", "expiry_warning_days": 7}),
    ("argon2_shaped_name", {"name": ARGON2_SHAPED, "expiry_warning_days": 7}),
    ("name_not_text", {"name": 5, "expiry_warning_days": 7}),
    ("missing_name", {"expiry_warning_days": 7}),
    ("negative_days", {"name": "Snacks", "expiry_warning_days": -1}),
    ("days_over_365", {"name": "Snacks", "expiry_warning_days": 366}),
    ("days_as_text", {"name": "Snacks", "expiry_warning_days": "7"}),
    ("fractional_days", {"name": "Snacks", "expiry_warning_days": 7.5}),
    ("boolean_days", {"name": "Snacks", "expiry_warning_days": True}),
    ("null_days", {"name": "Snacks", "expiry_warning_days": None}),
    ("missing_days", {"name": "Snacks"}),
    ("unknown_field", {"name": "Snacks", "expiry_warning_days": 7, "is_active": True}),
]


@pytest.mark.parametrize(
    "body", [b for _, b in INVALID_CREATES], ids=[i for i, _ in INVALID_CREATES]
)
async def test_invalid_creates_are_validation_errors_that_write_nothing(
    api: Api, data_engine: Engine, body: dict[str, Any]
) -> None:
    response = await api.client.post(API, json=body, headers=api.owner)

    assert_error(response, 422, "validation_error")
    assert JWT_SHAPED not in response.text
    assert ARGON2_SHAPED not in response.text
    assert category_count(data_engine) == len(SRS_DEFAULT_WINDOWS)
    assert category_audits(data_engine) == []


# --- Editing -----------------------------------------------------------------------------------


async def test_an_owner_changes_one_field_and_only_it_is_audited(
    api: Api, data_engine: Engine
) -> None:
    cid = category_id(data_engine, "Bakery")
    before = stored(data_engine, cid)

    response = await api.client.patch(
        f"{API}/{cid}", json={"expiry_warning_days": 3}, headers=api.owner
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["name"], body["expiry_warning_days"]) == ("Bakery", 3)  # name kept
    after = stored(data_engine, cid)
    assert (after["name"], after["expiry_warning_days"]) == ("Bakery", 3)
    assert after["updated_at"] > before["updated_at"]
    assert as_utc(body["updated_at"]) == after["updated_at"]
    assert category_audits(data_engine) == [
        {
            "action": "category.updated",
            "entity_type": "category",
            "entity_id": cid,
            "user_id": api.owner_id,
            "old_values": {"expiry_warning_days": 1},
            "new_values": {"expiry_warning_days": 3},
            "reason": None,
        }
    ]
    assert owner_lock_is_free(data_engine)


async def test_an_owner_changes_both_fields(api: Api, data_engine: Engine) -> None:
    cid = category_id(data_engine, "Other")

    response = await api.client.patch(
        f"{API}/{cid}",
        json={"name": " Household ", "expiry_warning_days": 30},
        headers=api.owner,
    )

    assert response.status_code == 200, response.text
    assert (response.json()["name"], response.json()["expiry_warning_days"]) == ("Household", 30)
    [audit] = category_audits(data_engine)
    assert audit["old_values"] == {"name": "Other", "expiry_warning_days": 7}
    assert audit["new_values"] == {"name": "Household", "expiry_warning_days": 30}


async def test_a_rename_is_audited_alone_and_keeps_the_stored_window(
    api: Api, data_engine: Engine
) -> None:
    cid = category_id(data_engine, "Frozen food")

    response = await api.client.patch(
        f"{API}/{cid}", json={"name": "Frozen goods"}, headers=api.owner
    )

    assert response.status_code == 200, response.text
    assert response.json()["expiry_warning_days"] == 14
    [audit] = category_audits(data_engine)
    assert (audit["old_values"], audit["new_values"]) == (
        {"name": "Frozen food"},
        {"name": "Frozen goods"},
    )


async def test_a_category_may_change_the_case_of_its_own_name(
    api: Api, data_engine: Engine
) -> None:
    cid = category_id(data_engine, "Dairy")

    response = await api.client.patch(f"{API}/{cid}", json={"name": "DAIRY"}, headers=api.owner)

    assert response.status_code == 200, response.text
    assert stored(data_engine, cid)["name"] == "DAIRY"
    [audit] = category_audits(data_engine)
    assert (audit["old_values"], audit["new_values"]) == ({"name": "Dairy"}, {"name": "DAIRY"})


@pytest.mark.parametrize(
    "body",
    [
        {"name": "Dairy"},
        {"expiry_warning_days": 2},
        {"name": "  Dairy  ", "expiry_warning_days": 2},
    ],
    ids=["same_name", "same_days", "same_both_untrimmed"],
)
async def test_a_patch_that_changes_nothing_returns_the_category_and_writes_nothing(
    api: Api, data_engine: Engine, body: dict[str, Any]
) -> None:
    cid = category_id(data_engine, "Dairy")
    before = stored(data_engine, cid)

    response = await api.client.patch(f"{API}/{cid}", json=body, headers=api.owner)

    assert response.status_code == 200, response.text
    assert (response.json()["name"], response.json()["expiry_warning_days"]) == ("Dairy", 2)
    assert stored(data_engine, cid) == before  # updated_at included
    assert category_audits(data_engine) == []
    assert owner_lock_is_free(data_engine)


@pytest.mark.parametrize("name", ["Bakery", "bakery", " BAKERY "])
async def test_renaming_to_another_categorys_name_is_a_conflict(
    api: Api, data_engine: Engine, name: str
) -> None:
    cid = category_id(data_engine, "Dairy")
    before = stored(data_engine, cid)

    response = await api.client.patch(
        f"{API}/{cid}", json={"name": name, "expiry_warning_days": 9}, headers=api.owner
    )

    assert_error(response, 409, "category_name_conflict")
    assert stored(data_engine, cid) == before  # the window change rolled back too
    assert category_audits(data_engine) == []


INVALID_PATCHES: list[tuple[str, dict[str, Any]]] = [
    ("empty_body", {}),
    ("null_name", {"name": None}),
    ("null_days", {"expiry_warning_days": None}),
    ("blank_name", {"name": "  "}),
    ("long_name", {"name": "x" * 81}),
    ("credential_shaped_name", {"name": f"a {JWT_SHAPED}"}),
    ("days_over_365", {"expiry_warning_days": 366}),
    ("days_as_text", {"expiry_warning_days": "3"}),
    ("is_active", {"is_active": False}),
    ("id", {"id": str(uuid.uuid4())}),
]


@pytest.mark.parametrize(
    "body", [b for _, b in INVALID_PATCHES], ids=[i for i, _ in INVALID_PATCHES]
)
async def test_invalid_patches_are_validation_errors_that_write_nothing(
    api: Api, data_engine: Engine, body: dict[str, Any]
) -> None:
    cid = category_id(data_engine, "Dairy")
    before = stored(data_engine, cid)

    response = await api.client.patch(f"{API}/{cid}", json=body, headers=api.owner)

    assert_error(response, 422, "validation_error")
    assert stored(data_engine, cid) == before
    assert category_audits(data_engine) == []


# --- The owner re-check, locks and transactions ------------------------------------------------


@pytest.fixture
def recheck_calls(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Counts calls of the owner re-check made by the category service (and their mode)."""
    calls: list[bool] = []
    original = categories.lock_and_recheck_owner

    async def counting(session: Any, actor_id: uuid.UUID, *, exclusive: bool = False) -> None:
        calls.append(exclusive)
        await original(session, actor_id, exclusive=exclusive)

    monkeypatch.setattr(categories, "lock_and_recheck_owner", counting)
    return calls


@pytest.mark.parametrize(
    ("method", "path", "body", "expected"),
    [
        ("GET", "", None, 200),
        ("GET", "/{cid}", None, 200),
        ("POST", "", {"name": "Snacks", "expiry_warning_days": 7}, 201),
        ("PATCH", "/{cid}", {"expiry_warning_days": 5}, 200),
        ("PATCH", "/{cid}", {"expiry_warning_days": 2}, 200),  # no change
    ],
    ids=["list", "view", "create", "edit", "edit_without_change"],
)
async def test_each_change_rechecks_the_owner_exactly_once_in_shared_mode(
    api: Api,
    data_engine: Engine,
    recheck_calls: list[bool],
    method: str,
    path: str,
    body: dict[str, Any] | None,
    expected: int,
) -> None:
    cid = category_id(data_engine, "Dairy")

    response = await api.client.request(
        method, API + path.format(cid=cid), json=body, headers=api.owner
    )

    assert response.status_code == expected, response.text
    assert recheck_calls == ([] if method == "GET" else [False])


ChangeRequest = Callable[[Api, uuid.UUID], Awaitable[Response]]


def _create(api: Api, _: uuid.UUID) -> Awaitable[Response]:
    return api.client.post(
        API, json={"name": "Snacks", "expiry_warning_days": 7}, headers=api.owner
    )


def _edit(api: Api, cid: uuid.UUID) -> Awaitable[Response]:
    return api.client.patch(f"{API}/{cid}", json={"expiry_warning_days": 9}, headers=api.owner)


@pytest.mark.parametrize("change", [_create, _edit], ids=["create", "edit"])
@pytest.mark.parametrize(
    ("demotion", "status_code", "code"),
    [
        ({"role": UserRole.INVENTORY_STAFF}, 403, "forbidden"),
        ({"is_active": False}, 401, "unauthorized"),
    ],
    ids=["demoted", "deactivated"],
)
async def test_an_owner_who_loses_their_rights_while_waiting_changes_nothing(
    api: Api,
    data_engine: Engine,
    change: ChangeRequest,
    demotion: dict[str, Any],
    status_code: int,
    code: str,
) -> None:
    cid = category_id(data_engine, "Dairy")
    before = stored(data_engine, cid)

    with holding_owner_lock(data_engine, exclusive=True) as holder:
        request = asyncio.create_task(change(api, cid))
        await wait_for_lock_waiters(data_engine, 1, SHARED_WAIT)
        # The request already passed require_roles; the demotion commits before it gets the lock.
        set_user(holder, api.owner_id, **demotion)
        holder.commit()
        response = await request

    assert_error(response, status_code, code)
    assert category_count(data_engine) == len(SRS_DEFAULT_WINDOWS)
    assert stored(data_engine, cid) == before
    assert category_audits(data_engine) == []
    assert owner_lock_is_free(data_engine)


@pytest.mark.parametrize("change", [_create, _edit], ids=["create", "edit"])
async def test_a_lock_timeout_is_a_503_that_changes_nothing(
    api: Api, data_engine: Engine, monkeypatch: pytest.MonkeyPatch, change: ChangeRequest
) -> None:
    monkeypatch.setattr("app.core.locks.LOCK_TIMEOUT", "200ms")
    cid = category_id(data_engine, "Dairy")
    before = stored(data_engine, cid)

    with holding_owner_lock(data_engine, exclusive=True):
        response = await change(api, cid)

    assert_error(response, 503, "service_unavailable")
    assert response.headers["Retry-After"] == "1"
    assert category_count(data_engine) == len(SRS_DEFAULT_WINDOWS)
    assert stored(data_engine, cid) == before
    assert category_audits(data_engine) == []


async def test_two_simultaneous_creates_differing_only_in_case_give_one_201_and_one_409(
    api: Api, data_engine: Engine
) -> None:
    with holding_owner_lock(data_engine, exclusive=True):
        requests = [
            asyncio.create_task(
                api.client.post(
                    API, json={"name": name, "expiry_warning_days": 7}, headers=api.owner
                )
            )
            for name in ("Snacks", "SNACKS")
        ]
        # Both are past validation and authentication and wait together; releasing the lock
        # lets them race to the unique index, which decides.
        await wait_for_lock_waiters(data_engine, 2, SHARED_WAIT)
    responses = await asyncio.gather(*requests)

    assert Counter(r.status_code for r in responses) == {201: 1, 409: 1}
    [loser] = [r for r in responses if r.status_code == 409]
    assert_error(loser, 409, "category_name_conflict")
    assert category_count(data_engine) == len(SRS_DEFAULT_WINDOWS) + 1
    assert [a["action"] for a in category_audits(data_engine)] == ["category.created"]


async def test_a_failure_after_the_write_rolls_the_change_back(
    api: Api, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    cid = category_id(data_engine, "Dairy")
    before = stored(data_engine, cid)

    async def failing_record(*_: Any, **__: Any) -> None:
        raise RuntimeError("audit write failed")

    monkeypatch.setattr("app.modules.audit.service.record", failing_record)

    edit = await api.client.patch(
        f"{API}/{cid}", json={"expiry_warning_days": 9}, headers=api.owner
    )
    create = await api.client.post(
        API, json={"name": "Snacks", "expiry_warning_days": 7}, headers=api.owner
    )

    assert edit.status_code == 500
    assert create.status_code == 500
    assert stored(data_engine, cid) == before
    assert category_count(data_engine) == len(SRS_DEFAULT_WINDOWS)
    assert owner_lock_is_free(data_engine)
