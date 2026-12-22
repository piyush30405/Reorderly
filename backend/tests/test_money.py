"""The price validator (ADR 0007 "Money")."""

from decimal import Decimal, getcontext

import pytest

from app.shared.money import InvalidPriceError, validate_price


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("12.5"), "12.50"),
        (Decimal("12.500"), "12.50"),
        (Decimal("0"), "0.00"),
        (Decimal("-0"), "0.00"),
        (Decimal("-0.000"), "0.00"),
        (45, "45.00"),
        (Decimal("1E+3"), "1000.00"),
        (Decimal("9999999999.99"), "9999999999.99"),
    ],
)
def test_accepted_prices_have_two_places(value: Decimal | int, expected: str) -> None:
    before = repr(getcontext())

    assert str(validate_price(value)) == expected
    assert repr(getcontext()) == before


@pytest.mark.parametrize(
    ("value", "rule"),
    [
        ("1.005", "too_many_decimal_places"),
        ("2.344", "too_many_decimal_places"),
        ("1e-400", "too_many_decimal_places"),
        ("-1", "negative"),
        ("-0.01", "negative"),
        ("NaN", "not_finite"),
        ("sNaN", "not_finite"),
        ("Infinity", "not_finite"),
        ("-Infinity", "not_finite"),
        ("10000000000", "out_of_range"),
        ("9999999999.991", "out_of_range"),
        ("1e400", "out_of_range"),
        ("1E+999999", "out_of_range"),
    ],
)
def test_rejected_prices(value: str, rule: str) -> None:
    with pytest.raises(InvalidPriceError) as caught:
        validate_price(Decimal(value), field="selling_price")

    assert (caught.value.status_code, caught.value.code) == (422, "invalid_price")
    assert caught.value.details == {"field": "selling_price", "rule": rule}


@pytest.mark.parametrize("value", [1.5, "1.50", True, None])
def test_wrong_types_are_programming_errors(value: object) -> None:
    with pytest.raises(TypeError):
        validate_price(value)  # type: ignore[arg-type]
