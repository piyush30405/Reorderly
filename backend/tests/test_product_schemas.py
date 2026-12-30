"""Catalogue request and response schemas (``app.modules.products.schemas``).

Pure unit tests: no database, no HTTP. The SKU rules are also compared with M7's database
pattern, so the schema can never accept a SKU the database would refuse, or the reverse.
"""

import re
import uuid
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from app.modules.products.models import SKU_PATTERN
from app.modules.products.schemas import (
    CATEGORY_NAME_MAX_LENGTH,
    DESCRIPTION_MAX_LENGTH,
    PRODUCT_NAME_MAX_LENGTH,
    REASON_MAX_LENGTH,
    CategoryCreate,
    CategoryRead,
    CategoryRef,
    CategoryUpdate,
    MoneyStr,
    ProductCreate,
    ProductRead,
    ProductUpdate,
    QuantityStr,
    StatusChange,
    normalise_product_numbers,
)
from app.shared.money import InvalidPriceError
from app.shared.quantities import InvalidQuantityError, QuantityUnit

JWT_SHAPED = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.c2lnbmF0dXJlLXZhbHVl"
ARGON2_SHAPED = "$argon2id$v=19$m=65536,t=3,p=4$c29tZXNhbHQ$c29tZWhhc2g"
CATEGORY_ID = uuid.uuid4()


def _product(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "category_id": str(CATEGORY_ID),
        "sku": "MILK-1L",
        "name": "Milk 1 L",
        "unit": "PIECE",
        "selling_price": "60.00",
        "cost_price": "50.00",
    }
    return values | overrides


def _errors(model: type[BaseModel], data: dict[str, Any]) -> list[dict[str, Any]]:
    with pytest.raises(ValidationError) as caught:
        model.model_validate(data)
    return caught.value.errors()


def _error_fields(model: type[BaseModel], data: dict[str, Any]) -> set[str]:
    return {".".join(str(part) for part in error["loc"]) for error in _errors(model, data)}


# --- SKU ---------------------------------------------------------------------------------------

_SKU_NORMALISED = {
    "already normal": ("MILK-1L", "MILK-1L"),
    "lower case": ("milk-1l", "MILK-1L"),
    "mixed case": ("Milk-1L", "MILK-1L"),
    "padded": ("  MILK-1L  ", "MILK-1L"),
    "padded with tab and newline": ("\tmilk-1l\n", "MILK-1L"),
    "punctuation": ("rice.basmati_5kg-01", "RICE.BASMATI_5KG-01"),
    "punctuation only": ("-._", "-._"),
    "single character": ("a", "A"),
    "digits": ("0001", "0001"),
    "64 characters": ("a" * 64, "A" * 64),
    "64 characters after trimming": ("  " + "b" * 64 + "  ", "B" * 64),
}


@pytest.mark.parametrize(("raw", "normalised"), _SKU_NORMALISED.values(), ids=_SKU_NORMALISED)
def test_skus_are_trimmed_and_upper_cased(raw: str, normalised: str) -> None:
    sku = ProductCreate.model_validate(_product(sku=raw)).sku

    assert sku == normalised
    assert re.fullmatch(SKU_PATTERN, sku)  # exactly what the database accepts


_SKU_REJECTED = {
    "empty": "",
    "spaces only": "   ",
    "tab only": "\t",
    "65 characters": "A" * 65,
    "inner space": "MILK 1L",
    "inner newline": "MILK\n1L",
    "slash": "MILK/1L",
    "at sign": "MILK@1L",
    "plus": "MILK+1",
    "comma": "MILK,1",
    "accented letter": "milké",
    # Non-ASCII letters that str.upper() would turn into valid ASCII SKUs.
    "sharp s becomes SS": "ß",
    "dotless i becomes I": "ı",  # noqa: RUF001  deliberately not ASCII
    "ff ligature becomes FF": "ﬀ",
    "fullwidth letters": "ＭＩＬＫ",  # noqa: RUF001  deliberately not ASCII
}


@pytest.mark.parametrize("raw", _SKU_REJECTED.values(), ids=_SKU_REJECTED)
def test_invalid_skus_are_rejected_on_the_sku_field(raw: str) -> None:
    assert _error_fields(ProductCreate, _product(sku=raw)) == {"sku"}


@pytest.mark.parametrize("raw", [123, None, ["MILK"]], ids=["number", "null", "list"])
def test_a_sku_must_be_a_string(raw: Any) -> None:
    assert _error_fields(ProductCreate, _product(sku=raw)) == {"sku"}


def test_the_sku_error_never_echoes_the_value() -> None:
    [error] = _errors(ProductCreate, _product(sku="secret-ß"))

    assert "secret" not in error["msg"]


# --- Text --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "field", "limit", "base"),
    [
        (CategoryCreate, "name", CATEGORY_NAME_MAX_LENGTH, {"expiry_warning_days": 2}),
        (ProductCreate, "name", PRODUCT_NAME_MAX_LENGTH, _product()),
        (ProductCreate, "description", DESCRIPTION_MAX_LENGTH, _product()),
    ],
    ids=["category-name", "product-name", "description"],
)
def test_text_length_limits_count_after_trimming(
    model: type[BaseModel], field: str, limit: int, base: dict[str, Any]
) -> None:
    accepted = model.model_validate(base | {field: "  " + "x" * limit + "  "})
    assert getattr(accepted, field) == "x" * limit

    assert _error_fields(model, base | {field: "x" * (limit + 1)}) == {field}


@pytest.mark.parametrize("name", ["", "   ", "\t\n"])
@pytest.mark.parametrize(
    ("model", "base"),
    [(CategoryCreate, {"expiry_warning_days": 2}), (ProductCreate, _product())],
    ids=["category", "product"],
)
def test_a_blank_name_is_rejected(model: type[BaseModel], base: dict[str, Any], name: str) -> None:
    assert _error_fields(model, base | {"name": name}) == {"name"}


def test_names_are_stored_trimmed() -> None:
    assert CategoryCreate(name="  Spices ", expiry_warning_days=30).name == "Spices"
    assert ProductCreate.model_validate(_product(name="  Milk 1 L  ")).name == "Milk 1 L"


@pytest.mark.parametrize("bad", ["Milk\x00", "Milk \ud800"], ids=["nul", "lone-surrogate"])
@pytest.mark.parametrize("field", ["name", "description"])
def test_text_postgresql_cannot_store_is_rejected(field: str, bad: str) -> None:
    assert _error_fields(ProductCreate, _product(**{field: bad})) == {field}


_CREDENTIAL_FIELDS = [
    (CategoryCreate, "name", {"expiry_warning_days": 2}),
    (CategoryUpdate, "name", {}),
    (ProductCreate, "name", _product()),
    (ProductCreate, "description", _product()),
    (ProductUpdate, "name", {}),
    (ProductUpdate, "description", {}),
    (StatusChange, "reason", {}),
]


@pytest.mark.parametrize("credential", [JWT_SHAPED, ARGON2_SHAPED], ids=["jwt", "argon2"])
@pytest.mark.parametrize(
    ("model", "field", "base"),
    _CREDENTIAL_FIELDS,
    ids=[f"{model.__name__}.{field}" for model, field, _ in _CREDENTIAL_FIELDS],
)
def test_credential_shaped_text_is_a_validation_error(
    model: type[BaseModel], field: str, base: dict[str, Any], credential: str
) -> None:
    # The audit log refuses these shapes with ValueError: rejecting them here keeps a 500 out.
    errors = _errors(model, base | {field: f"note {credential} end"})

    assert {".".join(map(str, error["loc"])) for error in errors} == {field}
    # Pydantic keeps the raw input on its error objects, but the API's 422 handler sends only
    # location, message and type (app/core/errors.py): the message must not repeat it.
    assert all(credential not in error["msg"] for error in errors)


def test_a_blank_description_means_none() -> None:
    assert ProductCreate.model_validate(_product(description="   ")).description is None
    assert ProductCreate.model_validate(_product()).description is None


# --- Unknown fields ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (CategoryCreate, {"name": "Spices", "expiry_warning_days": 2, "colour": "red"}),
        (CategoryUpdate, {"name": "Spices", "id": str(uuid.uuid4())}),
        (ProductCreate, _product(is_active=False)),
        (ProductUpdate, {"is_active": False}),
        (ProductUpdate, {"name": "Milk", "is_active": True}),
        (StatusChange, {"reason": "Seasonal", "note": "x"}),
    ],
    ids=[
        "category-create",
        "category-update",
        "product-create-is_active",
        "product-update-is_active",
        "product-update-is_active-with-other",
        "status-change",
    ],
)
def test_unknown_fields_are_rejected(model: type[BaseModel], data: dict[str, Any]) -> None:
    assert any(error["type"] == "extra_forbidden" for error in _errors(model, data))


# --- Warning days --------------------------------------------------------------------------------


@pytest.mark.parametrize("days", [0, 1, 365])
def test_warning_days_from_0_to_365_are_accepted(days: int) -> None:
    assert CategoryCreate(name="Spices", expiry_warning_days=days).expiry_warning_days == days


@pytest.mark.parametrize(
    "days", [-1, 366, True, 1.5, 2.0, "2", None], ids=lambda value: repr(value)
)
def test_other_warning_days_are_rejected(days: Any) -> None:
    data = {"name": "Spices", "expiry_warning_days": days}
    assert _error_fields(CategoryCreate, data) == {"expiry_warning_days"}


# --- PATCH bodies ---------------------------------------------------------------------------------


@pytest.mark.parametrize("model", [CategoryUpdate, ProductUpdate])
def test_a_patch_must_change_something(model: type[BaseModel]) -> None:
    [error] = _errors(model, {})

    assert "at least one field" in error["msg"]


@pytest.mark.parametrize("field", ["name", "expiry_warning_days"])
def test_category_fields_cannot_be_set_to_null(field: str) -> None:
    assert _error_fields(CategoryUpdate, {field: None}) == {field}


@pytest.mark.parametrize(
    "field",
    ["category_id", "sku", "name", "unit", "selling_price", "cost_price", "reorder_level"],
)
def test_required_product_fields_cannot_be_set_to_null(field: str) -> None:
    assert _error_fields(ProductUpdate, {field: None}) == {field}


@pytest.mark.parametrize("value", [None, "", "   "], ids=["null", "empty", "blank"])
def test_the_description_can_be_cleared(value: Any) -> None:
    update = ProductUpdate.model_validate({"description": value})

    assert update.changes() == {"description": None}


def test_changes_hold_only_the_sent_fields_after_validation() -> None:
    update = ProductUpdate.model_validate(
        {"sku": " milk-2l ", "name": " Milk 2 L ", "selling_price": "99.5"}
    )

    assert update.changes() == {
        "sku": "MILK-2L",
        "name": "Milk 2 L",
        "selling_price": Decimal("99.5"),
    }
    assert CategoryUpdate(expiry_warning_days=4).changes() == {"expiry_warning_days": 4}


# --- Status change --------------------------------------------------------------------------------


def test_a_status_change_body_is_optional_and_trims_its_reason() -> None:
    assert StatusChange().reason is None
    assert StatusChange.model_validate({"reason": None}).reason is None
    assert StatusChange.model_validate({"reason": "   "}).reason is None
    assert StatusChange(reason="  Seasonal stock  ").reason == "Seasonal stock"


def test_a_reason_may_have_up_to_500_characters() -> None:
    assert StatusChange(reason="r" * REASON_MAX_LENGTH).reason == "r" * REASON_MAX_LENGTH
    assert _error_fields(StatusChange, {"reason": "r" * (REASON_MAX_LENGTH + 1)}) == {"reason"}


# --- Numbers in requests -------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["60.00", 60, Decimal("60.00"), "1e400"], ids=repr)
def test_finite_amounts_reach_the_business_rules(value: Any) -> None:
    # The schema only refuses non-finite values; "1e400" is refused later by the validator
    # with invalid_price, never rounded or crashed on (ADR 0008).
    product = ProductCreate.model_validate(_product(selling_price=value))

    assert isinstance(product.selling_price, Decimal)


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", True], ids=repr)
@pytest.mark.parametrize("field", ["selling_price", "cost_price", "reorder_level"])
def test_non_finite_amounts_are_refused_by_the_schema(field: str, value: Any) -> None:
    assert _error_fields(ProductCreate, _product(**{field: value})) == {field}


def test_reorder_level_defaults_to_zero() -> None:
    assert ProductCreate.model_validate(_product()).reorder_level == Decimal("0")


def test_units_must_be_exact_upper_case_names() -> None:
    assert ProductCreate.model_validate(_product(unit="KG")).unit is QuantityUnit.KG
    assert _error_fields(ProductCreate, _product(unit="kg")) == {"unit"}
    assert _error_fields(ProductCreate, _product(unit="POUND")) == {"unit"}


def test_business_rules_quantise_valid_numbers_without_rounding() -> None:
    numbers = normalise_product_numbers(
        unit=QuantityUnit.KG,
        selling_price=Decimal("12.5"),
        cost_price=Decimal("10"),
        reorder_level=Decimal("0.75"),
    )

    assert (str(numbers.selling_price), str(numbers.cost_price)) == ("12.50", "10.00")
    assert str(numbers.reorder_level) == "0.750"


@pytest.mark.parametrize(
    ("overrides", "error", "field", "rule"),
    [
        ({"selling_price": Decimal("1.005")}, InvalidPriceError, "selling_price", None),
        ({"cost_price": Decimal("-1")}, InvalidPriceError, "cost_price", "negative"),
        ({"selling_price": Decimal("1e400")}, InvalidPriceError, "selling_price", None),
        (
            {"unit": QuantityUnit.PIECE, "reorder_level": Decimal("1.5")},
            InvalidQuantityError,
            "reorder_level",
            None,
        ),
        ({"reorder_level": Decimal("-1")}, InvalidQuantityError, "reorder_level", "negative"),
    ],
    ids=["price-3-places", "negative-cost", "price-1e400", "fraction-of-a-piece", "negative"],
)
def test_business_rule_violations_name_their_field(
    overrides: dict[str, Any], error: type[Exception], field: str, rule: str | None
) -> None:
    arguments: dict[str, Any] = {
        "unit": QuantityUnit.KG,
        "selling_price": Decimal("10"),
        "cost_price": Decimal("8"),
        "reorder_level": Decimal("0"),
    } | overrides

    with pytest.raises(error) as caught:
        normalise_product_numbers(**arguments)

    assert caught.value.details["field"] == field
    if rule is not None:
        assert caught.value.details["rule"] == rule


# --- Numbers and timestamps in responses ----------------------------------------------------------


class _Out(BaseModel):
    money: MoneyStr
    quantity: QuantityStr


@pytest.mark.parametrize(
    ("money", "expected"),
    [
        (Decimal("12.5"), "12.50"),
        (Decimal("0"), "0.00"),
        (Decimal("45.00"), "45.00"),
        (Decimal("1E+2"), "100.00"),  # never exponent notation
        (Decimal("9999999999.99"), "9999999999.99"),
    ],
)
def test_money_is_a_string_with_two_decimals(money: Decimal, expected: str) -> None:
    out = _Out(money=money, quantity=Decimal("0"))

    assert out.model_dump(mode="json")["money"] == expected
    assert out.model_dump()["money"] == expected  # in Python mode too


@pytest.mark.parametrize(
    ("quantity", "expected"),
    [
        (Decimal("2"), "2.000"),
        (Decimal("0.75"), "0.750"),
        (Decimal("999999999.999"), "999999999.999"),
    ],
)
def test_quantities_are_strings_with_three_decimals(quantity: Decimal, expected: str) -> None:
    assert _Out(money=Decimal("0"), quantity=quantity).model_dump(mode="json")["quantity"] == (
        expected
    )


@pytest.mark.parametrize(
    ("money", "quantity"),
    [(Decimal("1.005"), Decimal("0")), (Decimal("0"), Decimal("0.0005"))],
    ids=["money-3-places", "quantity-4-places"],
)
def test_output_never_rounds_an_over_precise_value(money: Decimal, quantity: Decimal) -> None:
    # Impossible with the database constraints; if it happened, failing beats hiding it.
    with pytest.raises(ValueError, match="decimal places"):
        _Out(money=money, quantity=quantity).model_dump(mode="json")


def test_a_product_serialises_with_string_numbers_utc_times_and_its_category() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    created = datetime(2026, 12, 29, 15, 30, tzinfo=ist)
    product = ProductRead(
        id=uuid.uuid4(),
        sku="MILK-1L",
        name="Milk 1 L",
        description=None,
        unit=QuantityUnit.PIECE,
        selling_price=Decimal("60"),
        cost_price=Decimal("50.5"),
        reorder_level=Decimal("12"),
        is_active=True,
        category=CategoryRef(id=CATEGORY_ID, name="Dairy"),
        created_at=created,
        updated_at=created,
    )

    data = product.model_dump(mode="json")
    assert (data["selling_price"], data["cost_price"], data["reorder_level"]) == (
        "60.00",
        "50.50",
        "12.000",
    )
    assert data["unit"] == "PIECE"
    assert data["category"] == {"id": str(CATEGORY_ID), "name": "Dairy"}
    assert data["created_at"] == "2026-12-29T10:00:00Z"
    assert product.created_at.tzinfo == UTC


def test_naive_timestamps_are_refused() -> None:
    with pytest.raises(ValidationError):
        CategoryRead(
            id=uuid.uuid4(),
            name="Dairy",
            expiry_warning_days=2,
            created_at=datetime(2026, 12, 29, 10, 0),
            updated_at=datetime(2026, 12, 29, 10, 0),
        )
