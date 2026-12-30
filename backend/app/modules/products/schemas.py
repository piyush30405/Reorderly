"""Catalogue request and response schemas (Phase 2 specification sections 4 and 7; ADR 0007,
ADR 0008; M8 plan decisions D6-D8, D10).

Requests
--------
* Every request model forbids unknown fields, so ``is_active`` in a ``PATCH`` is a 422.
* Text is stripped, length-checked, then refused if PostgreSQL could not store it
  (``SafeText``) or if it looks like a credential (D7). The audit log refuses JWT- and
  Argon2-shaped text with ``ValueError``; refusing it here turns what would be a 500 into a
  422 ``validation_error``.
* A SKU is trimmed and upper-cased, then must match M7's ``SKU_PATTERN``. Non-ASCII input is
  refused **before** upper-casing: ``"ß".upper()`` is ``"SS"`` and the dotless i (U+0131)
  upper-cases to ``"I"``, which would silently turn invalid input into a different, valid SKU.
* Prices and quantities are ``Decimal`` (JSON numbers arrive exact, ``DecimalJSONRoute``).
  The schema refuses only non-finite values; the business rules (range, sign, decimal places,
  the unit's precision) are applied by ``normalise_product_numbers`` with the shared
  validators, which report 422 ``invalid_price`` / ``invalid_quantity`` (ADR 0008).
* ``PATCH`` bodies must change at least one field. ``null`` is accepted only where the column
  is nullable (``description``); anywhere else it is a 422 on that field.

Responses
---------
* Money is a JSON string with exactly 2 decimals (``"45.00"``), quantities with exactly 3
  (``"0.750"``, ``"2.000"``; D10). Formatting never rounds: a stored value with more places
  than that is a bug and fails loudly instead of being hidden.
* Timestamps are ISO-8601 in UTC (NFR-06); the frontend shows them in the store's timezone.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.modules.audit.service import MAX_REASON_LENGTH, looks_like_credential
from app.modules.products.models import SKU_FORMAT_MESSAGE, SKU_PATTERN
from app.shared.money import validate_price
from app.shared.quantities import QuantityUnit, to_exact_places, validate_quantity
from app.shared.text import SafeText

# --- Limits (specification 4 "Field rules"; D8) --------------------------------------------

CATEGORY_NAME_MAX_LENGTH = 80
PRODUCT_NAME_MAX_LENGTH = 200
DESCRIPTION_MAX_LENGTH = 1000
REASON_MAX_LENGTH = MAX_REASON_LENGTH  # the audit log's own limit for reason
WARNING_DAYS_MIN = 0
WARNING_DAYS_MAX = 365

MONEY_DECIMAL_PLACES = 2
QUANTITY_DECIMAL_PLACES = 3

# --- Text ----------------------------------------------------------------------------------


def _reject_credential_shapes(value: str) -> str:
    # The audit log refuses these shapes (ValueError, so a 500). Never echo the value.
    if looks_like_credential(value):
        raise ValueError("Text must not look like an access token or a password hash")
    return value


def _text(max_length: int) -> Any:
    """Stripped text of 1..max_length characters, storable and not credential-shaped.

    The order matters and is tested: strip first, then the length limits, then the checks.
    (Nesting ``SafeText`` inside ``StringConstraints`` would check the length *before*
    stripping and accept a blank string.)
    """
    return Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=max_length),
        *SafeText.__metadata__,
        AfterValidator(_reject_credential_shapes),
    ]


CategoryName = _text(CATEGORY_NAME_MAX_LENGTH)
ProductName = _text(PRODUCT_NAME_MAX_LENGTH)
Description = _text(DESCRIPTION_MAX_LENGTH)
Reason = _text(REASON_MAX_LENGTH)


def _blank_to_none(value: Any) -> Any:
    """Optional free text: whitespace only means "none"."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


OptionalDescription = Annotated[Description | None, BeforeValidator(_blank_to_none)]
OptionalReason = Annotated[Reason | None, BeforeValidator(_blank_to_none)]

# --- SKU -----------------------------------------------------------------------------------


def normalise_sku(value: Any) -> Any:
    """Trim and upper-case a SKU. Non-ASCII text is refused, never upper-cased."""
    if not isinstance(value, str):
        return value  # the str type reports it
    value = value.strip()
    if not value.isascii():
        raise ValueError(SKU_FORMAT_MESSAGE)
    return value.upper()


Sku = Annotated[
    str,
    BeforeValidator(normalise_sku),
    StringConstraints(pattern=SKU_PATTERN),
]

# --- Numbers -------------------------------------------------------------------------------

# Request side: finite Decimal (Pydantic refuses NaN and infinity, and booleans). Range, sign
# and decimal places are business rules, checked by normalise_product_numbers.
Amount = Decimal

WarningDays = Annotated[int, Field(strict=True, ge=WARNING_DAYS_MIN, le=WARNING_DAYS_MAX)]


def _fixed_places(places: int) -> Any:
    def serialise(value: Decimal) -> str:
        exact = to_exact_places(value, places)
        if exact is None:
            # The database constraints make this impossible; if it happens, it is a bug, and
            # rounding it away would hide a wrong stored value.
            raise ValueError(f"value has more than {places} decimal places")
        return format(exact, "f")  # never exponent notation such as "1E+2"

    return PlainSerializer(serialise, return_type=str, when_used="always")


MoneyStr = Annotated[Decimal, _fixed_places(MONEY_DECIMAL_PLACES)]
QuantityStr = Annotated[Decimal, _fixed_places(QUANTITY_DECIMAL_PLACES)]


def _as_utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(UTC)


UtcDatetime = Annotated[datetime, AfterValidator(_as_utc)]


class ProductNumbers(BaseModel):
    """Prices and reorder level after the business rules: quantised, exact, in range."""

    selling_price: Decimal
    cost_price: Decimal
    reorder_level: Decimal


def normalise_product_numbers(
    *,
    unit: QuantityUnit,
    selling_price: Decimal,
    cost_price: Decimal,
    reorder_level: Decimal,
) -> ProductNumbers:
    """Apply the price and quantity rules (ADR 0007, ADR 0008) against the product's unit.

    The service calls this with the **effective** values: on ``PATCH`` the stored ones for
    anything not sent, so a unit change re-checks the existing reorder level (specification 4).
    Raises ``InvalidPriceError`` (422 ``invalid_price``) or ``InvalidQuantityError`` (422
    ``invalid_quantity``), naming the field. Never rounds.
    """
    return ProductNumbers(
        selling_price=validate_price(selling_price, field="selling_price"),
        cost_price=validate_price(cost_price, field="cost_price"),
        reorder_level=validate_quantity(
            reorder_level, unit, allow_zero=True, field="reorder_level"
        ),
    )


# --- Shared model behaviour ------------------------------------------------------------------


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Update(_Request):
    """A PATCH body: at least one field, and ``null`` only where the column allows it."""

    @model_validator(mode="after")
    def _at_least_one_field(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to change")
        return self

    def changes(self) -> dict[str, Any]:
        """Only the fields the request sent, with their validated values."""
        return {name: getattr(self, name) for name in self.model_fields_set}


def _not_null(value: Any) -> Any:
    if value is None:
        raise ValueError("This field cannot be null")
    return value


# --- Categories ------------------------------------------------------------------------------


class CategoryCreate(_Request):
    name: CategoryName
    expiry_warning_days: WarningDays


class CategoryUpdate(_Update):
    name: CategoryName | None = None
    expiry_warning_days: WarningDays | None = None

    @field_validator("name", "expiry_warning_days", mode="before")
    @classmethod
    def _refuse_null(cls, value: Any) -> Any:
        return _not_null(value)


class CategoryRead(BaseModel):
    id: uuid.UUID
    name: str
    expiry_warning_days: int
    created_at: UtcDatetime
    updated_at: UtcDatetime


class CategoryRef(BaseModel):
    """The category as shown inside a product."""

    id: uuid.UUID
    name: str


# --- Products --------------------------------------------------------------------------------


class ProductCreate(_Request):
    category_id: uuid.UUID
    sku: Sku
    name: ProductName
    description: OptionalDescription = None
    unit: QuantityUnit
    selling_price: Amount
    cost_price: Amount
    reorder_level: Amount = Decimal("0")


class ProductUpdate(_Update):
    """Any product field except ``is_active`` (only the transition endpoints change it)."""

    category_id: uuid.UUID | None = None
    sku: Sku | None = None
    name: ProductName | None = None
    description: OptionalDescription = None
    unit: QuantityUnit | None = None
    selling_price: Amount | None = None
    cost_price: Amount | None = None
    reorder_level: Amount | None = None

    @field_validator(
        "category_id",
        "sku",
        "name",
        "unit",
        "selling_price",
        "cost_price",
        "reorder_level",
        mode="before",
    )
    @classmethod
    def _refuse_null(cls, value: Any) -> Any:
        # description is the only nullable column; null there clears it.
        return _not_null(value)


class StatusChange(_Request):
    """Optional body of ``POST /products/{id}/deactivate`` and ``/reactivate``."""

    reason: OptionalReason = None


class ProductRead(BaseModel):
    id: uuid.UUID
    sku: str
    name: str
    description: str | None
    unit: QuantityUnit
    selling_price: MoneyStr
    cost_price: MoneyStr
    reorder_level: QuantityStr
    is_active: bool
    category: CategoryRef
    created_at: UtcDatetime
    updated_at: UtcDatetime
