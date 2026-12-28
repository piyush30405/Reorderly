"""Product catalogue tables: seeded categories, every database constraint, and ORM round trips.

Runs on the data-test database. The values go in as **direct SQL** (Phase 2 specification
12, "Quantities" and "Prices"): the constraints are the backstop for anything that bypasses
the service layer, so they are tested without it. Each rejection is identified by SQLSTATE
and constraint name, never by message text.
"""

import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.products.models import (
    FRACTIONAL_UNITS,
    PRODUCT_UNITS,
    SKU_PATTERN,
    Product,
    ProductCategory,
)
from app.shared.quantities import UNIT_DECIMAL_PLACES, QuantityUnit

CHECK_VIOLATION = "23514"
UNIQUE_VIOLATION = "23505"
FOREIGN_KEY_VIOLATION = "23503"
NOT_NULL_VIOLATION = "23502"
NUMERIC_OUT_OF_RANGE = "22003"
STRING_TOO_LONG = "22001"

SRS_DEFAULT_WINDOWS = {
    "Dairy": 2,
    "Bakery": 1,
    "Fruits and vegetables": 2,
    "Packaged food": 7,
    "Frozen food": 14,
    "Other": 7,
}

_INSERT_PRODUCT = text(
    "INSERT INTO products (category_id, sku, name, unit, selling_price, cost_price, "
    "reorder_level, is_active) "
    "VALUES (:category_id, :sku, :name, :unit, CAST(:selling_price AS numeric), "
    "CAST(:cost_price AS numeric), CAST(:reorder_level AS numeric), :is_active) "
    "RETURNING id"
)


def _category_id(engine: Engine, name: str = "Dairy") -> uuid.UUID:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT id FROM product_categories WHERE name = :name"), {"name": name}
        ).scalar_one()


def _product(engine: Engine, **overrides: Any) -> dict[str, Any]:
    """A valid product row; numbers are strings, cast to numeric by PostgreSQL itself."""
    values: dict[str, Any] = {
        "category_id": _category_id(engine),
        "sku": "MILK-1L",
        "name": "Milk 1 L",
        "unit": "PIECE",
        "selling_price": "60.00",
        "cost_price": "50.00",
        "reorder_level": "0",
        "is_active": True,
    }
    return values | overrides


def _insert(engine: Engine, **overrides: Any) -> uuid.UUID:
    with engine.begin() as conn:
        return conn.execute(_INSERT_PRODUCT, _product(engine, **overrides)).scalar_one()


def _rejection(engine: Engine, statement: Any, params: dict[str, Any]) -> tuple[str, str | None]:
    """(SQLSTATE, constraint name) of the error the statement raises; nothing is committed."""
    with pytest.raises(DBAPIError) as caught, engine.begin() as conn:
        conn.execute(statement, params)
    orig = caught.value.orig
    return orig.sqlstate, orig.diag.constraint_name


def _product_rejection(engine: Engine, **overrides: Any) -> tuple[str, str | None]:
    return _rejection(engine, _INSERT_PRODUCT, _product(engine, **overrides))


def _stored(engine: Engine, product_id: uuid.UUID, column: str) -> Any:
    with engine.connect() as conn:
        return conn.execute(
            text(f"SELECT {column} FROM products WHERE id = :id"), {"id": product_id}
        ).scalar_one()


# --- Seeded categories ---------------------------------------------------------------------------


def test_the_seeded_categories_are_the_srs_defaults(data_engine: Engine) -> None:
    with data_engine.connect() as conn:
        rows = conn.execute(text("SELECT name, expiry_warning_days FROM product_categories"))
        assert dict(rows.all()) == SRS_DEFAULT_WINDOWS


# --- Prices: the money_amount domain and the column checks (ADR 0007) ------------------------

_PRICE_REJECTIONS = [
    ("1.005", "money_amount_two_decimals"),
    ("NaN", "money_amount_finite"),
    ("Infinity", "money_amount_finite"),
    ("-Infinity", "money_amount_finite"),
    ("10000000000", "money_amount_range"),
    ("-10000000000", "money_amount_range"),  # the domain's lower bound, before ">= 0"
]


@pytest.mark.parametrize("column", ["selling_price", "cost_price"])
@pytest.mark.parametrize(("value", "constraint"), _PRICE_REJECTIONS)
def test_invalid_prices_are_rejected_by_the_named_domain_constraint(
    data_engine: Engine, column: str, value: str, constraint: str
) -> None:
    assert _product_rejection(data_engine, **{column: value}) == (CHECK_VIOLATION, constraint)


@pytest.mark.parametrize("column", ["selling_price", "cost_price"])
def test_a_negative_price_is_rejected_by_the_column_check(data_engine: Engine, column: str) -> None:
    # The domain allows negatives (future refunds); the column does not.
    assert _product_rejection(data_engine, **{column: "-1.00"}) == (
        CHECK_VIOLATION,
        f"ck_products_{column}_non_negative",
    )


@pytest.mark.parametrize("column", ["selling_price", "cost_price"])
@pytest.mark.parametrize(
    ("value", "stored"),
    [
        ("12.500", Decimal("12.500")),  # trailing zeros are not extra precision
        ("12.5", Decimal("12.5")),
        ("0", Decimal("0")),
        ("9999999999.99", Decimal("9999999999.99")),
    ],
)
def test_valid_prices_are_stored_exactly(
    data_engine: Engine, column: str, value: str, stored: Decimal
) -> None:
    product_id = _insert(data_engine, **{column: value})

    result = _stored(data_engine, product_id, column)
    assert isinstance(result, Decimal)
    assert result == stored
    assert str(result) == str(stored)  # never rounded or rescaled by the database


@pytest.mark.parametrize("column", ["selling_price", "cost_price"])
def test_a_missing_price_is_rejected(data_engine: Engine, column: str) -> None:
    # The domain itself allows NULL; the column is NOT NULL.
    assert _product_rejection(data_engine, **{column: None}) == (NOT_NULL_VIOLATION, None)


# --- reorder_level: NUMERIC(12,3) and its checks (ADR 0008) -----------------------------------


@pytest.mark.parametrize(
    ("unit", "value", "constraint"),
    [
        ("PIECE", "NaN", "ck_products_reorder_level_not_nan"),
        ("KG", "NaN", "ck_products_reorder_level_not_nan"),
        ("KG", "-1", "ck_products_reorder_level_non_negative"),
        ("PIECE", "-1", "ck_products_reorder_level_non_negative"),
        ("PIECE", "1.5", "ck_products_reorder_level_unit_precision"),
        ("GRAM", "0.5", "ck_products_reorder_level_unit_precision"),
    ],
)
def test_invalid_reorder_levels_are_rejected_by_the_named_constraint(
    data_engine: Engine, unit: str, value: str, constraint: str
) -> None:
    assert _product_rejection(data_engine, unit=unit, reorder_level=value) == (
        CHECK_VIOLATION,
        constraint,
    )


@pytest.mark.parametrize("value", ["Infinity", "-Infinity", "1000000000"])
def test_out_of_range_reorder_levels_are_rejected_by_the_column_type(
    data_engine: Engine, value: str
) -> None:
    # NUMERIC(12,3) itself refuses these, with SQLSTATE 22003 and no constraint name.
    assert _product_rejection(data_engine, unit="KG", reorder_level=value) == (
        NUMERIC_OUT_OF_RANGE,
        None,
    )


@pytest.mark.parametrize(
    ("unit", "value", "stored"),
    [
        ("KG", "0.750", Decimal("0.750")),
        ("LITRE", "1.5", Decimal("1.500")),
        ("PIECE", "2.000", Decimal("2.000")),
        ("ML", "0", Decimal("0.000")),
        ("KG", "999999999.999", Decimal("999999999.999")),
    ],
)
def test_valid_reorder_levels_are_accepted(
    data_engine: Engine, unit: str, value: str, stored: Decimal
) -> None:
    product_id = _insert(data_engine, unit=unit, reorder_level=value)

    assert _stored(data_engine, product_id, "reorder_level") == stored


# --- Other product constraints -----------------------------------------------------------------


@pytest.mark.parametrize("unit", ["LB", "kg", "Piece", ""])
def test_an_unknown_unit_is_rejected(data_engine: Engine, unit: str) -> None:
    assert _product_rejection(data_engine, unit=unit) == (CHECK_VIOLATION, "ck_products_unit_valid")


@pytest.mark.parametrize("unit", PRODUCT_UNITS)
def test_every_allowed_unit_is_accepted(data_engine: Engine, unit: str) -> None:
    _insert(data_engine, unit=unit, sku=f"SKU-{unit}")


# --- SKU format: ck_products_sku_format (M7 review finding P2-1) -------------------------------

_VALID_SKUS = {
    "uppercase": "MILK1L",
    "single character": "A",
    "digits only": "0001",
    "allowed punctuation": "RICE.BASMATI_5KG-01",
    "punctuation only": "-._",
    "64 characters": "A" * 64,
}

_INVALID_SKUS = {
    "empty": "",
    "one space": " ",
    "spaces only": "   ",
    "tab only": "\t",
    "lowercase": "milk-1l",
    "mixed case": "Milk-1L",
    "leading space": " MILK-1L",
    "trailing space": "MILK-1L ",
    "inner space": "MILK 1L",
    "trailing newline": "MILK-1L\n",
    "leading newline": "\nMILK-1L",
    "slash": "MILK/1L",
    "at sign": "MILK@1L",
    "hash": "MILK#1",
    "plus": "MILK+1",
    "comma": "MILK,1",
    "accented letter": "MILKÉ",
    "fullwidth letters": "ＭＩＬＫ",  # noqa: RUF001  deliberately not ASCII
    "dotted capital I": "MİLK",  # U+0130
}


@pytest.mark.parametrize("sku", _VALID_SKUS.values(), ids=_VALID_SKUS.keys())
def test_a_normalised_sku_is_accepted_and_stored_unchanged(data_engine: Engine, sku: str) -> None:
    product_id = _insert(data_engine, sku=sku)

    assert _stored(data_engine, product_id, "sku") == sku


@pytest.mark.parametrize("sku", _INVALID_SKUS.values(), ids=_INVALID_SKUS.keys())
def test_a_sku_outside_the_normalised_form_is_rejected(data_engine: Engine, sku: str) -> None:
    assert _product_rejection(data_engine, sku=sku) == (CHECK_VIOLATION, "ck_products_sku_format")


def test_a_65_character_sku_is_rejected(data_engine: Engine) -> None:
    # varchar(64) refuses it first (SQLSTATE 22001, no constraint name), so the CHECK never
    # sees it through this column; the CHECK's own pattern refuses it too (next assertion).
    assert _product_rejection(data_engine, sku="A" * 65) == (STRING_TOO_LONG, None)


def test_the_sku_pattern_itself_allows_1_to_64_characters(data_engine: Engine) -> None:
    # The check's length limit, independent of the column type, evaluated by PostgreSQL.
    with data_engine.connect() as conn:
        matches = conn.execute(
            text(
                "SELECT CAST(:empty AS text) ~ :pattern, CAST(:max AS text) ~ :pattern, "
                "CAST(:over AS text) ~ :pattern"
            ),
            {"empty": "", "max": "A" * 64, "over": "A" * 65, "pattern": SKU_PATTERN},
        ).one()

    assert tuple(matches) == (False, True, False)


def test_case_variants_of_one_sku_cannot_coexist(data_engine: Engine) -> None:
    _insert(data_engine, sku="MILK-1L")

    # The lower-case and padded spellings are refused by the format check, so the only way
    # to write this SKU again is the exact normalised form, which the unique key refuses.
    assert _product_rejection(data_engine, sku="milk-1l", name="Other") == (
        CHECK_VIOLATION,
        "ck_products_sku_format",
    )
    assert _product_rejection(data_engine, sku=" MILK-1L", name="Other") == (
        CHECK_VIOLATION,
        "ck_products_sku_format",
    )
    assert _product_rejection(data_engine, sku="MILK-1L", name="Other") == (
        UNIQUE_VIOLATION,
        "uq_products_sku",
    )


@pytest.mark.parametrize("name", ["", "   "])
def test_a_blank_product_name_is_rejected(data_engine: Engine, name: str) -> None:
    assert _product_rejection(data_engine, name=name) == (
        CHECK_VIOLATION,
        "ck_products_name_not_blank",
    )


@pytest.mark.parametrize("first_is_active", [True, False])
def test_the_sku_is_unique_even_against_an_inactive_product(
    data_engine: Engine, first_is_active: bool
) -> None:
    _insert(data_engine, is_active=first_is_active)

    assert _product_rejection(data_engine, name="Another product") == (
        UNIQUE_VIOLATION,
        "uq_products_sku",
    )


def test_a_product_needs_an_existing_category(data_engine: Engine) -> None:
    assert _product_rejection(data_engine, category_id=uuid.uuid4()) == (
        FOREIGN_KEY_VIOLATION,
        "fk_products_category_id_product_categories",
    )


def test_a_category_with_products_cannot_be_deleted(data_engine: Engine) -> None:
    _insert(data_engine)

    assert _rejection(
        data_engine,
        text("DELETE FROM product_categories WHERE name = 'Dairy'"),
        {},
    ) == (FOREIGN_KEY_VIOLATION, "fk_products_category_id_product_categories")


def test_defaults_for_a_new_product(data_engine: Engine) -> None:
    with data_engine.begin() as conn:
        row = (
            conn.execute(
                text(
                    "INSERT INTO products (category_id, sku, name, unit, selling_price, "
                    "cost_price) VALUES (:category, 'BREAD-1', 'Bread', 'PIECE', 40, 30) "
                    "RETURNING reorder_level, is_active, description, created_at, updated_at"
                ),
                {"category": _category_id(data_engine, "Bakery")},
            )
            .mappings()
            .one()
        )

    assert row["reorder_level"] == Decimal("0.000")
    assert row["is_active"] is True
    assert row["description"] is None
    assert row["created_at"] is not None and row["created_at"].utcoffset() is not None
    assert row["updated_at"] == row["created_at"]


# --- Category constraints ----------------------------------------------------------------------

_INSERT_CATEGORY = text(
    "INSERT INTO product_categories (name, expiry_warning_days) VALUES (:name, :days)"
)


@pytest.mark.parametrize("name", ["dairy", "DAIRY", "Dairy", "fRUITS AND VEGETABLES"])
def test_category_names_are_unique_ignoring_case(data_engine: Engine, name: str) -> None:
    assert _rejection(data_engine, _INSERT_CATEGORY, {"name": name, "days": 3}) == (
        UNIQUE_VIOLATION,
        "uq_product_categories_name_ci",
    )


@pytest.mark.parametrize("name", ["", "   "])
def test_a_blank_category_name_is_rejected(data_engine: Engine, name: str) -> None:
    assert _rejection(data_engine, _INSERT_CATEGORY, {"name": name, "days": 3}) == (
        CHECK_VIOLATION,
        "ck_product_categories_name_not_blank",
    )


@pytest.mark.parametrize("days", [-1, 366])
def test_a_warning_window_outside_0_to_365_days_is_rejected(data_engine: Engine, days: int) -> None:
    assert _rejection(data_engine, _INSERT_CATEGORY, {"name": "Spices", "days": days}) == (
        CHECK_VIOLATION,
        "ck_product_categories_expiry_warning_days_range",
    )


@pytest.mark.parametrize("days", [0, 365])
def test_warning_windows_of_0_and_365_days_are_accepted(data_engine: Engine, days: int) -> None:
    with data_engine.begin() as conn:
        conn.execute(_INSERT_CATEGORY, {"name": f"Edge {days}", "days": days})


# --- The model and the shared unit list ---------------------------------------------------------


def test_the_unit_check_lists_exactly_the_shared_units() -> None:
    assert tuple(unit.value for unit in QuantityUnit) == PRODUCT_UNITS
    assert (
        tuple(unit.value for unit, places in UNIT_DECIMAL_PLACES.items() if places > 0)
        == FRACTIONAL_UNITS
    )


# --- ORM round trips ---------------------------------------------------------------------------


async def _reload(session: AsyncSession, product_id: uuid.UUID) -> Product:
    """Read the row again, so server-side values (defaults, updated_at) are current."""
    product = await session.scalar(
        select(Product).where(Product.id == product_id).execution_options(populate_existing=True)
    )
    assert product is not None
    return product


async def test_product_round_trip_through_the_orm(db_session: AsyncSession) -> None:
    category_id = await db_session.scalar(
        select(ProductCategory.id).where(ProductCategory.name == "Fruits and vegetables")
    )
    assert category_id is not None
    product = Product(
        category_id=category_id,
        sku="APPLE-KG",
        name="Apples",
        description="Shimla apples",
        unit="KG",
        selling_price=Decimal("180.00"),
        cost_price=Decimal("145.50"),
        reorder_level=Decimal("2.750"),
    )
    db_session.add(product)
    await db_session.commit()

    loaded = await _reload(db_session, product.id)
    assert (loaded.selling_price, loaded.cost_price, loaded.reorder_level) == (
        Decimal("180.00"),
        Decimal("145.50"),
        Decimal("2.750"),
    )
    assert all(
        isinstance(value, Decimal)
        for value in (loaded.selling_price, loaded.cost_price, loaded.reorder_level)
    )
    assert loaded.is_active is True


async def test_updating_a_product_through_the_orm_moves_updated_at(
    db_session: AsyncSession,
) -> None:
    category_id = await db_session.scalar(
        select(ProductCategory.id).where(ProductCategory.name == "Dairy")
    )
    product = Product(
        category_id=category_id,
        sku="CURD-500G",
        name="Curd 500 g",
        unit="PIECE",
        selling_price=Decimal("35.00"),
        cost_price=Decimal("28.00"),
    )
    db_session.add(product)
    await db_session.commit()
    created = (await _reload(db_session, product.id)).updated_at

    product.selling_price = Decimal("36.00")
    await db_session.commit()

    assert (await _reload(db_session, product.id)).updated_at > created


async def test_a_price_violation_through_the_orm_names_the_domain_constraint(
    db_session: AsyncSession,
) -> None:
    category_id = await db_session.scalar(
        select(ProductCategory.id).where(ProductCategory.name == "Dairy")
    )
    db_session.add(
        Product(
            category_id=category_id,
            sku="BUTTER-100G",
            name="Butter 100 g",
            unit="PIECE",
            selling_price=Decimal("1.005"),
            cost_price=Decimal("1.00"),
        )
    )
    with pytest.raises(DBAPIError) as caught:
        await db_session.flush()
    await db_session.rollback()

    assert caught.value.orig.sqlstate == CHECK_VIOLATION
    assert caught.value.orig.diag.constraint_name == "money_amount_two_decimals"
