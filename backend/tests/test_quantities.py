"""The shared quantity validator (ADR 0008)."""

from decimal import Decimal, getcontext, localcontext

import pytest

from app.shared.quantities import (
    MAX_QUANTITY,
    UNIT_DECIMAL_PLACES,
    InvalidQuantityError,
    QuantityUnit,
    validate_quantity,
)

WHOLE_UNITS = ["PIECE", "PACK", "BOX", "DOZEN", "GRAM", "ML"]
FRACTIONAL_UNITS = ["KG", "LITRE"]


def _rule(value: Decimal, unit: str = "KG", *, allow_zero: bool = False) -> str:
    with pytest.raises(InvalidQuantityError) as caught:
        validate_quantity(value, QuantityUnit(unit), allow_zero=allow_zero)
    error = caught.value
    assert (error.status_code, error.code) == (422, "invalid_quantity")
    assert error.details["field"] == "quantity"
    assert error.details["unit"] == unit
    assert error.message
    return error.details["rule"]


def _ok(value: Decimal | int, unit: str, *, allow_zero: bool = False) -> str:
    result = validate_quantity(value, QuantityUnit(unit), allow_zero=allow_zero)
    assert isinstance(result, Decimal)
    return str(result)


def test_precision_table_covers_exactly_the_eight_units() -> None:
    assert set(UNIT_DECIMAL_PLACES) == set(QuantityUnit)
    assert {u.value for u, places in UNIT_DECIMAL_PLACES.items() if places == 3} == set(
        FRACTIONAL_UNITS
    )
    assert sorted(u.value for u in QuantityUnit) == sorted(WHOLE_UNITS + FRACTIONAL_UNITS)


@pytest.mark.parametrize("unit", WHOLE_UNITS)
def test_whole_number_units(unit: str) -> None:
    assert _ok(Decimal("2.000"), unit) == "2"
    assert _ok(7, unit) == "7"
    assert _ok(Decimal("1E+3"), unit) == "1000"
    assert _ok(Decimal("999999999"), unit) == "999999999"
    assert _rule(Decimal("1.5"), unit) == "too_many_decimal_places"
    assert _rule(Decimal("1.001"), unit) == "too_many_decimal_places"


@pytest.mark.parametrize("unit", FRACTIONAL_UNITS)
def test_fractional_units(unit: str) -> None:
    assert _ok(Decimal("0.750"), unit) == "0.750"
    assert _ok(Decimal("0.001"), unit) == "0.001"
    assert _ok(Decimal("2"), unit) == "2.000"
    assert _ok(Decimal("1.50000000"), unit) == "1.500"
    assert _ok(MAX_QUANTITY, unit) == "999999999.999"
    assert _rule(Decimal("0.7505"), unit) == "too_many_decimal_places"
    assert _rule(Decimal("0.0001"), unit) == "too_many_decimal_places"


def test_decimal_places_detail() -> None:
    with pytest.raises(InvalidQuantityError) as caught:
        validate_quantity(
            Decimal("1.5"), QuantityUnit.PIECE, allow_zero=False, field="reorder_level"
        )

    assert caught.value.details == {
        "field": "reorder_level",
        "unit": "PIECE",
        "rule": "too_many_decimal_places",
        "max_decimal_places": 0,
    }


@pytest.mark.parametrize("value", ["NaN", "sNaN", "Infinity", "-Infinity", "-NaN"])
def test_non_finite(value: str) -> None:
    assert _rule(Decimal(value)) == "not_finite"


@pytest.mark.parametrize("value", ["-1", "-0.001", "-1e400"])
def test_negative(value: str) -> None:
    assert _rule(Decimal(value), allow_zero=True) == "negative"


@pytest.mark.parametrize("value", ["0", "-0", "0.000", "0E-10"])
def test_zero(value: str) -> None:
    assert _rule(Decimal(value)) == "zero_not_allowed"
    assert _ok(Decimal(value), "KG", allow_zero=True) == "0.000"
    assert _ok(Decimal(value), "PIECE", allow_zero=True) == "0"


@pytest.mark.parametrize(
    "value", ["1000000000", "999999999.9991", "1e400", "1E+999999", "1E+999999999999"]
)
def test_out_of_range(value: str) -> None:
    assert _rule(Decimal(value)) == "out_of_range"


@pytest.mark.parametrize(
    "value",
    ["1e-400", "1E-999999999999", "1.000000000000000000000000000000000000001", "0." + "1" * 40],
)
def test_tiny_and_very_precise_values_are_never_rounded(value: str) -> None:
    assert _rule(Decimal(value)) == "too_many_decimal_places"


@pytest.mark.parametrize("value", [1.5, 1.0, "1", True, False, None])
def test_wrong_types_are_programming_errors(value: object) -> None:
    with pytest.raises(TypeError):
        validate_quantity(value, QuantityUnit.KG, allow_zero=True)  # type: ignore[arg-type]


def test_global_decimal_context_is_neither_used_nor_changed() -> None:
    with localcontext() as context:
        context.prec = 2
        context.clear_flags()
        before = repr(getcontext())

        assert _ok(Decimal("123456.789"), "KG") == "123456.789"
        assert _rule(Decimal("1.0005")) == "too_many_decimal_places"

        assert repr(getcontext()) == before
