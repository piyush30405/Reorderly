"""PostgreSQL errors from catalogue writes, mapped to the API's error contract
(Phase 2 specification 3.2 and 4; ADR 0008 "Numeric edge cases never become a 500").

The schemas and validators reject bad input first; these mappings are the backstop for what
reaches the database anyway, for example a race between two requests. Each mapping is keyed on
the SQLSTATE **and** the constraint name, and is specific to the table being written, because
the same SQLSTATE means different things on different tables (22003 on ``products`` can only
be ``reorder_level``; on ``product_categories`` it would be a bug).

Anything not listed returns ``None``: the caller re-raises the original error, so an
unexpected database error stays a visible 500 instead of being disguised as a client error.

A duplicate SKU is reported separately (``is_sku_conflict``): its response needs the id of the
product that holds the SKU, which only a fresh read after the rollback can provide.
"""

from collections.abc import Mapping
from typing import Final

from sqlalchemy.exc import DBAPIError

from app.core.errors import AppError, ServiceUnavailableError
from app.core.locks import is_lock_timeout
from app.modules.products.errors import (
    CategoryNameConflictError,
    CategoryNotFoundError,
    InvalidFieldError,
)
from app.modules.products.models import SKU_FORMAT_MESSAGE
from app.shared.money import InvalidPriceError
from app.shared.quantities import InvalidQuantityError

UNIQUE_VIOLATION: Final = "23505"
FOREIGN_KEY_VIOLATION: Final = "23503"
CHECK_VIOLATION: Final = "23514"
NUMERIC_VALUE_OUT_OF_RANGE: Final = "22003"

SKU_UNIQUE: Final = "uq_products_sku"
CATEGORY_NAME_UNIQUE: Final = "uq_product_categories_name_ci"
PRODUCT_CATEGORY_FK: Final = "fk_products_category_id_product_categories"

# money_amount domain constraints (ADR 0007). A domain violation does not say which column
# failed, so the field is reported as "price"; the validators name the exact field first.
_PRICE_DOMAIN_RULES: Final[Mapping[str, str]] = {
    "money_amount_finite": "not_finite",
    "money_amount_two_decimals": "too_many_decimal_places",
    "money_amount_range": "out_of_range",
}
_PRICE_COLUMN_CHECKS: Final[Mapping[str, str]] = {
    "ck_products_selling_price_non_negative": "selling_price",
    "ck_products_cost_price_non_negative": "cost_price",
}
_REORDER_LEVEL_RULES: Final[Mapping[str, str]] = {
    "ck_products_reorder_level_not_nan": "not_finite",
    "ck_products_reorder_level_non_negative": "negative",
    "ck_products_reorder_level_unit_precision": "too_many_decimal_places",
}
# Rules the schemas enforce first: (field, rule, message).
_PRODUCT_FIELD_CHECKS: Final[Mapping[str, tuple[str, str, str]]] = {
    "ck_products_sku_format": ("sku", "sku_format", SKU_FORMAT_MESSAGE),
    "ck_products_name_not_blank": ("name", "blank", "Name must not be blank"),
    "ck_products_unit_valid": ("unit", "unknown_unit", "Unit is not one of the allowed units"),
}
_CATEGORY_FIELD_CHECKS: Final[Mapping[str, tuple[str, str, str]]] = {
    "ck_product_categories_name_not_blank": ("name", "blank", "Name must not be blank"),
    "ck_product_categories_expiry_warning_days_range": (
        "expiry_warning_days",
        "out_of_range",
        "Expiry warning days must be between 0 and 365",
    ),
}


def _sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


def _constraint(exc: DBAPIError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


def is_sku_conflict(exc: DBAPIError) -> bool:
    """The insert or update collided with another product's SKU (``uq_products_sku``)."""
    return _sqlstate(exc) == UNIQUE_VIOLATION and _constraint(exc) == SKU_UNIQUE


def _invalid_field(check: tuple[str, str, str]) -> InvalidFieldError:
    field, rule, message = check
    return InvalidFieldError(field=field, message=message, rule=rule)


def _invalid_price(field: str, rule: str) -> InvalidPriceError:
    return InvalidPriceError(
        f"{field} is not a valid price", details={"field": field, "rule": rule}
    )


def _invalid_reorder_level(rule: str) -> InvalidQuantityError:
    return InvalidQuantityError(
        "reorder_level is not a valid quantity",
        details={"field": "reorder_level", "rule": rule},
    )


def map_product_error(exc: DBAPIError) -> AppError | None:
    """The API error for a failed write to ``products``, or ``None`` to re-raise.

    Not handled here: a duplicate SKU (``is_sku_conflict``), which needs the existing id.
    """
    if is_lock_timeout(exc):
        return ServiceUnavailableError()
    state, constraint = _sqlstate(exc), _constraint(exc)
    if state == NUMERIC_VALUE_OUT_OF_RANGE:
        # Only reorder_level can overflow: the price domain is unscaled and reports every
        # violation by constraint name (ADR 0008).
        return _invalid_reorder_level("out_of_range")
    if constraint is None:
        return None
    if state == CHECK_VIOLATION:
        if constraint in _PRICE_DOMAIN_RULES:
            return _invalid_price("price", _PRICE_DOMAIN_RULES[constraint])
        if constraint in _PRICE_COLUMN_CHECKS:
            return _invalid_price(_PRICE_COLUMN_CHECKS[constraint], "negative")
        if constraint in _REORDER_LEVEL_RULES:
            return _invalid_reorder_level(_REORDER_LEVEL_RULES[constraint])
        if constraint in _PRODUCT_FIELD_CHECKS:
            return _invalid_field(_PRODUCT_FIELD_CHECKS[constraint])
    if state == FOREIGN_KEY_VIOLATION and constraint == PRODUCT_CATEGORY_FK:
        return CategoryNotFoundError()
    return None


def map_category_error(exc: DBAPIError) -> AppError | None:
    """The API error for a failed write to ``product_categories``, or ``None`` to re-raise."""
    if is_lock_timeout(exc):
        return ServiceUnavailableError()
    state, constraint = _sqlstate(exc), _constraint(exc)
    if state == UNIQUE_VIOLATION and constraint == CATEGORY_NAME_UNIQUE:
        return CategoryNameConflictError()
    if state == CHECK_VIOLATION and constraint in _CATEGORY_FIELD_CHECKS:
        return _invalid_field(_CATEGORY_FIELD_CHECKS[constraint])
    return None
