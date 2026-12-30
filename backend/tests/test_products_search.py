"""Product listing and search on real PostgreSQL (M8.4; Phase 2 specification sections 4 and
7; ADR 0006 A7; M8 plan decisions D3, D6).

``GET /products`` filters by status and category and is ordered by ``name, id``.
``GET /products/search`` matches a name containing ``q`` or a SKU starting with it, ignoring
case, and ranks exact SKU, SKU prefix, then name. Both are paginated ``{items, total, limit,
offset}``. Nothing here depends on timing or table size.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pytest
from httpx import URL, AsyncClient, Response
from sqlalchemy import Engine, text

from app.modules.auth.models import UserRole
from app.modules.products import service
from app.shared.pagination import MAX_PAGE_OFFSET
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
SEARCH = f"{API}/search"
PAGE_FIELDS = {"items", "total", "limit", "offset"}
ITEM_FIELDS = {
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


def make(engine: Engine, sku: str, name: str, **overrides: Any) -> str:
    """A product inserted directly; its id as the API returns it."""
    return str(create_product(engine, sku=sku, name=name, **overrides))


def query(url: str, **params: Any) -> dict[str, Any]:
    """The URL's own query (such as ``q``) plus ``params``: httpx's ``params=`` replaces it."""
    return dict(URL(url).params) | params


def ids(response: Response) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


def db_order(engine: Engine, where: str = "is_active") -> list[str]:
    """The ids PostgreSQL itself returns in ``name, id`` order (its own collation)."""
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT id FROM products WHERE {where} ORDER BY name, id"))
        return [str(row_id) for row_id in rows.scalars()]


def assert_validation_error(response: Response, parameter: str) -> None:
    assert response.status_code == 422, response.text
    body = response.json()["error"]
    assert body["code"] == "validation_error"
    assert any(detail["location"][-1] == parameter for detail in body["details"]), body


def as_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    assert parsed.utcoffset() == timedelta(0), value
    return parsed


# --- Access (ADR 0006 A7, D6) ------------------------------------------------------------------


@pytest.mark.parametrize("url", [API, f"{SEARCH}?q=milk"], ids=["list", "search"])
@pytest.mark.parametrize("role", ["owner", "staff"])
async def test_both_roles_list_and_search_with_cost_price(
    api: Api, data_engine: Engine, url: str, role: str
) -> None:
    product = make(data_engine, "MILK-1L", "Milk 1 L")

    response = await api.client.get(url, headers=getattr(api, role))

    assert ids(response) == [product]
    assert response.json()["items"][0]["cost_price"] == "50.00"


@pytest.mark.parametrize("url", [API, f"{SEARCH}?q=milk"], ids=["list", "search"])
async def test_signed_out_callers_get_401(api: Api, url: str) -> None:
    response = await api.client.get(url)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


# --- Status (specification 4 and 7) ------------------------------------------------------------


@pytest.mark.parametrize("endpoint", ["list", "search"])
@pytest.mark.parametrize(
    ("status", "expected"),
    [(None, ["active"]), ("active", ["active"]), ("inactive", ["inactive"]), ("all", None)],
    ids=["default", "active", "inactive", "all"],
)
async def test_status_selects_active_inactive_or_all(
    api: Api, data_engine: Engine, endpoint: str, status: str | None, expected: list[str] | None
) -> None:
    made = {
        "active": make(data_engine, "MILK-A", "Milk active"),
        "inactive": make(data_engine, "MILK-I", "Milk inactive", is_active=False),
    }
    params = {"q": "milk"} if endpoint == "search" else {}
    if status is not None:
        params["status"] = status

    response = await api.client.get(
        SEARCH if endpoint == "search" else API, params=params, headers=api.staff
    )

    wanted = list(made.values()) if expected is None else [made[key] for key in expected]
    assert sorted(ids(response)) == sorted(wanted)
    assert response.json()["total"] == len(wanted)


@pytest.mark.parametrize("url", [API, f"{SEARCH}?q=milk"], ids=["list", "search"])
@pytest.mark.parametrize("status", ["deleted", "Active", "ALL", ""])
async def test_an_unknown_status_is_a_validation_error(api: Api, url: str, status: str) -> None:
    response = await api.client.get(url, params=query(url, status=status), headers=api.owner)

    assert_validation_error(response, "status")


# --- Category filter (list only) ---------------------------------------------------------------


async def test_the_category_filter_combines_with_status(api: Api, data_engine: Engine) -> None:
    dairy, bakery = category_id(data_engine, "Dairy"), category_id(data_engine, "Bakery")
    make(data_engine, "MILK-1", "Milk", category_id=dairy)
    bread = make(data_engine, "BREAD-1", "Bread", category_id=bakery)
    old_bun = make(data_engine, "BUN-1", "Bun", category_id=bakery, is_active=False)

    active = await api.client.get(API, params={"category_id": str(bakery)}, headers=api.owner)
    inactive = await api.client.get(
        API, params={"category_id": str(bakery), "status": "inactive"}, headers=api.owner
    )
    both = await api.client.get(
        API, params={"category_id": str(bakery), "status": "all"}, headers=api.owner
    )

    assert ids(active) == [bread]
    assert ids(inactive) == [old_bun]
    assert ids(both) == [bread, old_bun]  # "Bread" < "Bun"
    assert all(item["category"]["name"] == "Bakery" for item in both.json()["items"])


async def test_an_unknown_category_is_an_empty_page(api: Api, data_engine: Engine) -> None:
    make(data_engine, "MILK-1", "Milk")

    response = await api.client.get(
        API, params={"category_id": str(uuid.uuid4())}, headers=api.owner
    )

    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0, "limit": 25, "offset": 0}


@pytest.mark.parametrize("value", ["not-a-uuid", "", "123"])
async def test_a_malformed_category_id_is_a_validation_error(api: Api, value: str) -> None:
    response = await api.client.get(API, params={"category_id": value}, headers=api.owner)

    assert_validation_error(response, "category_id")


# --- Order (D3) --------------------------------------------------------------------------------


async def test_the_list_follows_the_databases_name_then_id_order(
    api: Api, data_engine: Engine
) -> None:
    for number, name in enumerate(
        ["banana", "Apple", "apple", "Cheese", "Cheese", "Cheese", "Banana", "zucchini", "Éclair"]
    ):
        make(data_engine, f"P-{number}", name)

    response = await api.client.get(API, headers=api.owner)

    assert ids(response) == db_order(data_engine)
    cheeses = [item["id"] for item in response.json()["items"] if item["name"] == "Cheese"]
    assert cheeses == sorted(cheeses, key=uuid.UUID)  # equal names: id order


# --- Pagination ----------------------------------------------------------------------------------


@pytest.mark.parametrize("endpoint", ["list", "search"])
async def test_pages_cover_every_row_exactly_once(
    api: Api, data_engine: Engine, endpoint: str
) -> None:
    for number in range(7):
        make(data_engine, f"P-{number}", "Same name" if number % 2 else f"Item {number}")
    base = {"q": "e"} if endpoint == "search" else {}
    url = SEARCH if endpoint == "search" else API
    full = await api.client.get(url, params=base | {"limit": 100}, headers=api.owner)

    pages = [
        await api.client.get(url, params=base | {"limit": 3, "offset": offset}, headers=api.owner)
        for offset in (0, 3, 6)
    ]

    assert [len(ids(page)) for page in pages] == [3, 3, 1]
    assert [item for page in pages for item in ids(page)] == ids(full)
    assert len(set(ids(full))) == 7
    assert {page.json()["total"] for page in pages} == {7}
    assert [(page.json()["limit"], page.json()["offset"]) for page in pages] == [
        (3, 0),
        (3, 3),
        (3, 6),
    ]


@pytest.mark.parametrize("url", [API, f"{SEARCH}?q=milk"], ids=["list", "search"])
async def test_defaults_and_pages_past_the_end(api: Api, data_engine: Engine, url: str) -> None:
    make(data_engine, "MILK-1", "Milk")

    default = await api.client.get(url, headers=api.owner)
    past_end = await api.client.get(url, params=query(url, offset=5), headers=api.owner)
    furthest = await api.client.get(
        url, params=query(url, offset=MAX_PAGE_OFFSET), headers=api.owner
    )

    assert (default.json()["limit"], default.json()["offset"], default.json()["total"]) == (
        25,
        0,
        1,
    )
    assert past_end.json() == {"items": [], "total": 1, "limit": 25, "offset": 5}
    assert furthest.status_code == 200
    assert furthest.json()["items"] == []


@pytest.mark.parametrize("url", [API, f"{SEARCH}?q=milk"], ids=["list", "search"])
@pytest.mark.parametrize(
    ("parameter", "value", "accepted"),
    [
        ("limit", "1", True),
        ("limit", "100", True),
        ("limit", "0", False),
        ("limit", "101", False),
        ("limit", "-1", False),
        ("limit", "ten", False),
        ("limit", "2.5", False),
        ("offset", "0", True),
        ("offset", "-1", False),
        ("offset", str(MAX_PAGE_OFFSET + 1), False),
        ("offset", "1e3", False),
    ],
)
async def test_pagination_bounds(
    api: Api, url: str, parameter: str, value: str, accepted: bool
) -> None:
    response = await api.client.get(url, params=query(url, **{parameter: value}), headers=api.owner)

    if accepted:
        assert response.status_code == 200, response.text
    else:
        assert_validation_error(response, parameter)


# --- Search matching and ranking (specification 4) -------------------------------------------


@pytest.fixture
def milk_catalogue(data_engine: Engine) -> dict[str, str]:
    return {
        "exact": make(data_engine, "MILK", "Plain item"),
        "prefix": make(data_engine, "MILK-1L", "Zeta carton"),
        "name_b": make(data_engine, "BM-2", "Buttermilk"),
        "name_t": make(data_engine, "TM-1", "Toned MILK"),
        "sku_middle": make(data_engine, "XMILK", "Cheese"),  # SKU contains, not starts with
        "description": make(data_engine, "RICE-1", "Rice", description="goes with milk"),
    }


@pytest.mark.parametrize("q", ["milk", "MILK", "MiLk", "  milk  "])
async def test_search_ranks_exact_sku_then_sku_prefix_then_names_ignoring_case(
    api: Api, milk_catalogue: dict[str, str], q: str
) -> None:
    response = await api.client.get(SEARCH, params={"q": q}, headers=api.staff)

    assert ids(response) == [
        milk_catalogue["exact"],
        milk_catalogue["prefix"],
        milk_catalogue["name_b"],  # "Buttermilk" < "Toned MILK"
        milk_catalogue["name_t"],
    ]
    assert response.json()["total"] == 4


async def test_name_matches_anywhere_in_the_name(api: Api, data_engine: Engine) -> None:
    start = make(data_engine, "A-1", "Milk powder")
    middle = make(data_engine, "A-2", "Skimmed milk powder")
    end = make(data_engine, "A-3", "Oat milk")
    make(data_engine, "A-4", "Mil k")

    response = await api.client.get(SEARCH, params={"q": "milk"}, headers=api.owner)

    assert sorted(ids(response)) == sorted([start, middle, end])


async def test_equal_ranks_and_names_fall_back_to_id(api: Api, data_engine: Engine) -> None:
    same = [make(data_engine, f"T-{n}", "Toned milk") for n in range(4)]

    response = await api.client.get(SEARCH, params={"q": "toned"}, headers=api.owner)

    assert ids(response) == sorted(same, key=uuid.UUID)


async def test_no_match_is_an_empty_page(api: Api, data_engine: Engine) -> None:
    make(data_engine, "MILK-1", "Milk")

    response = await api.client.get(SEARCH, params={"q": "zzz"}, headers=api.owner)

    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0, "limit": 25, "offset": 0}


async def test_an_empty_catalogue_lists_as_an_empty_page(api: Api) -> None:
    response = await api.client.get(API, headers=api.owner)

    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0, "limit": 25, "offset": 0}


# --- Wildcards are literal (specification 4) ---------------------------------------------------


@pytest.fixture
def wildcard_catalogue(data_engine: Engine) -> dict[str, str]:
    return {
        "percent": make(data_engine, "P-1", "50% off"),
        "no_percent": make(data_engine, "P-2", "500 off"),
        "underscore": make(data_engine, "P-3", "a_b mix"),
        "letter": make(data_engine, "P-4", "axb mix"),
        "backslash": make(data_engine, "P-5", "back\\slash"),
        "no_backslash": make(data_engine, "P-6", "backslash"),
        "sku_underscore": make(data_engine, "A_B1", "Plain one"),
        "sku_letter": make(data_engine, "AXB1", "Plain two"),
    }


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("50%", ["percent"]),
        ("%", ["percent"]),
        ("a_b", ["sku_underscore", "underscore"]),  # SKU prefix ranks first
        ("_", ["underscore"]),  # "A_B1" contains "_" but does not start with it
        ("\\", ["backslash"]),
        ("back\\s", ["backslash"]),
        ("%%", []),
    ],
)
async def test_like_wildcards_in_q_match_only_themselves(
    api: Api, wildcard_catalogue: dict[str, str], q: str, expected: list[str]
) -> None:
    response = await api.client.get(SEARCH, params={"q": q}, headers=api.owner)

    assert ids(response) == [wildcard_catalogue[key] for key in expected]


def test_escape_like_escapes_the_backslash_first() -> None:
    assert service.escape_like("50%_\\x") == "50\\%\\_\\\\x"
    assert service.escape_like("plain") == "plain"


# --- The search query parameter ----------------------------------------------------------------


@pytest.mark.parametrize(
    "params",
    [{}, {"q": ""}, {"q": "   "}, {"q": "x" * 201}, {"q": "a\x00b"}],
    ids=["missing", "empty", "blank", "too_long", "nul"],
)
async def test_an_invalid_q_is_a_validation_error_never_a_500(
    api: Api, params: dict[str, str]
) -> None:
    response = await api.client.get(SEARCH, params=params, headers=api.owner)

    assert_validation_error(response, "q")


@pytest.mark.parametrize("q", ["x" * 200, f"  {'x' * 200}  "], ids=["200", "200_padded"])
async def test_q_of_200_characters_after_trimming_is_accepted(api: Api, q: str) -> None:
    response = await api.client.get(SEARCH, params={"q": q}, headers=api.owner)

    assert response.status_code == 200, response.text


async def test_search_is_not_taken_for_a_product_id(api: Api, data_engine: Engine) -> None:
    product = make(data_engine, "MILK-1", "Milk")

    search = await api.client.get(SEARCH, params={"q": "milk"}, headers=api.owner)
    view = await api.client.get(f"{API}/{product}", headers=api.owner)
    missing_q = await api.client.get(SEARCH, headers=api.owner)

    assert ids(search) == [product]
    assert view.status_code == 200
    assert view.json()["id"] == product
    assert_validation_error(missing_q, "q")  # a query error, not "search is not a UUID"


# --- Response shape and numbers ----------------------------------------------------------------


@pytest.mark.parametrize("url", [API, f"{SEARCH}?q=p-"], ids=["list", "search"])
async def test_items_match_the_single_product_view_exactly(
    api: Api, data_engine: Engine, url: str
) -> None:
    kilos = make(
        data_engine,
        "P-KG",
        "Paneer",
        unit="KG",
        selling_price="12.5",
        cost_price="10",
        reorder_level="0.75",
        description="Fresh",
    )
    pieces = make(data_engine, "P-PC", "Paneer pack", reorder_level="2")

    response = await api.client.get(url, headers=api.staff)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == PAGE_FIELDS
    items = {item["id"]: item for item in body["items"]}
    assert set(items) == {kilos, pieces}
    for product_id, item in items.items():
        assert set(item) == ITEM_FIELDS
        as_utc(item["created_at"])
        as_utc(item["updated_at"])
        single = await api.client.get(f"{API}/{product_id}", headers=api.staff)
        assert item == single.json()
    assert (items[kilos]["selling_price"], items[kilos]["cost_price"]) == ("12.50", "10.00")
    assert items[kilos]["reorder_level"] == "0.750"
    assert items[pieces]["reorder_level"] == "2.000"
    assert items[kilos]["category"]["name"] == "Dairy"


# --- Read-only -----------------------------------------------------------------------------------


async def test_listing_and_search_take_no_owner_lock_and_write_nothing(
    api: Api, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    make(data_engine, "MILK-1", "Milk")

    async def refuse(*_: Any, **__: Any) -> None:
        raise AssertionError("a read took the owner lock")

    monkeypatch.setattr(service, "lock_and_recheck_owner", refuse)

    listed = await api.client.get(API, headers=api.owner)
    searched = await api.client.get(SEARCH, params={"q": "milk"}, headers=api.owner)

    assert (listed.status_code, searched.status_code) == (200, 200)
    assert audit_rows(data_engine) == []
    assert owner_lock_is_free(data_engine)


# --- Index use (specification 3.3; agreed M8.4 check) ------------------------------------------


@pytest.mark.parametrize("q", ["milk", "mi", "50%_"])
def test_the_search_query_can_use_both_trigram_indexes(data_engine: Engine, q: str) -> None:
    """EXPLAIN the service's own search statement. Sequential scans are switched off inside a
    read-only transaction (SET LOCAL, undone at rollback) so the plan shows which indexes the
    query *can* use, whatever the table's size: no timing, no row counts."""
    statement = service.search_statement(q, "active").limit(25).offset(0)

    with data_engine.connect() as conn:
        # The SQL and parameters exactly as the driver would receive them for this statement.
        compiled = statement.compile(dialect=conn.dialect)
        with conn.begin() as transaction:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            # With only sequential scans off, a near-empty table makes a full walk of another
            # index (such as ix_products_category_id, under a nested loop) the cheapest plan.
            # Turning those off too leaves bitmap scans, which need an index condition: only
            # the trigram indexes can supply one for this WHERE clause.
            for setting in ("enable_seqscan", "enable_indexscan", "enable_nestloop"):
                conn.execute(text(f"SET LOCAL {setting} = off"))
            plan = "\n".join(
                conn.exec_driver_sql(f"EXPLAIN (COSTS OFF) {compiled}", compiled.params).scalars()
            )
            transaction.rollback()
        assert conn.execute(text("SHOW enable_seqscan")).scalar_one() == "on"

    assert "ix_products_name_trgm" in plan, plan
    assert "ix_products_sku_trgm" in plan, plan
