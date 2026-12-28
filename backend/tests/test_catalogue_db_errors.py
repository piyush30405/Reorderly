"""Mapping PostgreSQL errors from catalogue writes to the API error contract
(``app.modules.products.db_errors``; specification 3.2 and 4; ADR 0008).

Every error here is a **real** one raised by PostgreSQL on the data-test database, inside a
transaction that is rolled back, then mapped. Unknown errors, and one table's constraints
passed to the other table's mapping, must stay unmapped so the caller re-raises them.
"""

import uuid
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from app.core.errors import AppError, ServiceUnavailableError
from app.modules.products.db_errors import (
    is_sku_conflict,
    map_category_error,
    map_product_error,
)
from app.modules.products.errors import (
    CategoryNameConflictError,
    CategoryNotFoundError,
    InvalidFieldError,
)
from app.shared.money import InvalidPriceError
from app.shared.quantities import InvalidQuantityError
from tests.catalogue_support import create_product, holding_owner_lock


def _error(engine: Engine, sql: str, params: dict[str, Any] | None = None) -> DBAPIError:
    """The error PostgreSQL raises for ``sql``; nothing is committed."""
    with pytest.raises(DBAPIError) as caught, engine.begin() as conn:
        conn.execute(text(sql), params or {})
    return caught.value


def _product_error(engine: Engine, **overrides: Any) -> DBAPIError:
    """The error PostgreSQL raises when the shared helper inserts this product (rolled back)."""
    with pytest.raises(DBAPIError) as caught:
        create_product(engine, **overrides)
    return caught.value


def _api(error: AppError | None) -> tuple[int, str, Any]:
    assert error is not None, "expected a mapped error"
    return error.status_code, error.code, error.details


# --- products: prices --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "rule"),
    [
        ("1.005", "too_many_decimal_places"),
        ("NaN", "not_finite"),
        ("Infinity", "not_finite"),
        ("10000000000", "out_of_range"),
    ],
)
@pytest.mark.parametrize("column", ["selling_price", "cost_price"])
def test_price_domain_violations_are_invalid_price(
    data_engine: Engine, column: str, value: str, rule: str
) -> None:
    mapped = map_product_error(_product_error(data_engine, **{column: value}))

    assert isinstance(mapped, InvalidPriceError)
    # The domain does not say which column failed; the validators name it first.
    assert _api(mapped) == (422, "invalid_price", {"field": "price", "rule": rule})


@pytest.mark.parametrize("field", ["selling_price", "cost_price"])
def test_a_negative_price_is_invalid_price_on_its_field(data_engine: Engine, field: str) -> None:
    mapped = map_product_error(_product_error(data_engine, **{field: "-1.00"}))

    assert _api(mapped) == (422, "invalid_price", {"field": field, "rule": "negative"})


# --- products: reorder_level ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("unit", "value", "rule"),
    [
        ("PIECE", "NaN", "not_finite"),
        ("KG", "-1", "negative"),
        ("PIECE", "1.5", "too_many_decimal_places"),
        ("KG", "Infinity", "out_of_range"),  # 22003: the column type itself, no constraint
        ("KG", "1000000000", "out_of_range"),
    ],
)
def test_reorder_level_violations_are_invalid_quantity(
    data_engine: Engine, unit: str, value: str, rule: str
) -> None:
    mapped = map_product_error(_product_error(data_engine, unit=unit, reorder_level=value))

    assert isinstance(mapped, InvalidQuantityError)
    assert _api(mapped) == (422, "invalid_quantity", {"field": "reorder_level", "rule": rule})


# --- products: other fields ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "field", "rule"),
    [
        ({"sku": "milk-1l"}, "sku", "sku_format"),
        ({"name": "   "}, "name", "blank"),
        ({"unit": "POUND"}, "unit", "unknown_unit"),
    ],
)
def test_field_check_violations_are_validation_errors_on_the_field(
    data_engine: Engine, overrides: dict[str, str], field: str, rule: str
) -> None:
    mapped = map_product_error(_product_error(data_engine, **overrides))

    assert isinstance(mapped, InvalidFieldError)
    status, code, details = _api(mapped)
    assert (status, code) == (422, "validation_error")
    assert [(item["location"], item["type"]) for item in details] == [(["body", field], rule)]


def test_an_unknown_category_is_category_not_found(data_engine: Engine) -> None:
    error = _product_error(data_engine, category_id=uuid.uuid4())  # no such category

    mapped = map_product_error(error)
    assert isinstance(mapped, CategoryNotFoundError)
    assert _api(mapped) == (422, "category_not_found", {"field": "category_id"})


def test_a_duplicate_sku_is_reported_separately(data_engine: Engine) -> None:
    create_product(data_engine, sku="MILK-1L")

    error = _product_error(data_engine, sku="MILK-1L")

    assert is_sku_conflict(error)
    # It needs the existing product's id, which only the service can read after rollback.
    assert map_product_error(error) is None


# --- categories --------------------------------------------------------------------------------


def test_a_duplicate_category_name_ignoring_case_is_a_conflict(data_engine: Engine) -> None:
    error = _error(
        data_engine,
        "INSERT INTO product_categories (name, expiry_warning_days) VALUES ('dAIRY', 2)",
    )

    mapped = map_category_error(error)
    assert isinstance(mapped, CategoryNameConflictError)
    assert _api(mapped) == (409, "category_name_conflict", {"field": "name"})
    assert not is_sku_conflict(error)


@pytest.mark.parametrize(
    ("name", "days", "field", "rule"),
    [("  ", 2, "name", "blank"), ("Spices", 366, "expiry_warning_days", "out_of_range")],
)
def test_category_check_violations_are_validation_errors(
    data_engine: Engine, name: str, days: int, field: str, rule: str
) -> None:
    error = _error(
        data_engine,
        "INSERT INTO product_categories (name, expiry_warning_days) VALUES (:name, :days)",
        {"name": name, "days": days},
    )

    status, code, details = _api(map_category_error(error))
    assert (status, code) == (422, "validation_error")
    assert [(item["location"], item["type"]) for item in details] == [(["body", field], rule)]


# --- lock timeouts --------------------------------------------------------------------------------


@pytest.mark.parametrize("mapping", [map_product_error, map_category_error])
def test_a_lock_timeout_is_a_503(data_engine: Engine, mapping: Any) -> None:
    with holding_owner_lock(data_engine, exclusive=True):
        error = _error(
            data_engine,
            "SET LOCAL lock_timeout = '100ms'; SELECT pg_advisory_xact_lock_shared(1, 0)",
        )

    mapped = mapping(error)
    assert isinstance(mapped, ServiceUnavailableError)
    assert mapped.headers == {"Retry-After": "1"}


# --- Never mapped: unexpected errors stay visible -------------------------------------------------


def test_unexpected_product_errors_are_not_mapped(data_engine: Engine) -> None:
    errors = [
        _error(data_engine, "SELECT 1 / 0"),  # 22012, nothing to do with the catalogue
        _error(data_engine, "SELECT * FROM no_such_table"),  # 42P01
        # 23502: NOT NULL is a programming error, not a client error.
        _product_error(data_engine, selling_price=None),
        _error(  # 23505 on the primary key, not the SKU
            data_engine,
            "INSERT INTO product_categories (id, name, expiry_warning_days) "
            "SELECT id, 'Copy', 1 FROM product_categories LIMIT 1",
        ),
    ]

    for error in errors:
        assert map_product_error(error) is None
        assert map_category_error(error) is None
        assert not is_sku_conflict(error)


def test_each_mapping_ignores_the_other_tables_constraints(data_engine: Engine) -> None:
    category_check = _error(
        data_engine,
        "INSERT INTO product_categories (name, expiry_warning_days) VALUES ('Spices', 366)",
    )
    category_overflow = _error(  # 22003 on an integer column: never a reorder level
        data_engine,
        "INSERT INTO product_categories (name, expiry_warning_days) VALUES ('Spices', 3000000000)",
    )
    product_check = _product_error(data_engine, sku="milk-1l")

    assert map_product_error(category_check) is None
    assert map_category_error(category_overflow) is None
    assert map_category_error(product_check) is None
