"""Units of measure and the single quantity validator (docs/adr/0008).

Every module that accepts a quantity calls ``validate_quantity``: PostgreSQL silently
rounds extra decimal places in NUMERIC(12,3), so this is the guard against that.
"""

from decimal import ROUND_HALF_EVEN, Context, Decimal, InvalidOperation, localcontext
from enum import StrEnum

from fastapi import status

from app.core.errors import AppError


class QuantityUnit(StrEnum):
    PIECE = "PIECE"
    PACK = "PACK"
    BOX = "BOX"
    DOZEN = "DOZEN"
    KG = "KG"
    GRAM = "GRAM"
    LITRE = "LITRE"
    ML = "ML"


UNIT_DECIMAL_PLACES: dict[QuantityUnit, int] = {
    QuantityUnit.PIECE: 0,
    QuantityUnit.PACK: 0,
    QuantityUnit.BOX: 0,
    QuantityUnit.DOZEN: 0,
    QuantityUnit.KG: 3,
    QuantityUnit.GRAM: 0,
    QuantityUnit.LITRE: 3,
    QuantityUnit.ML: 0,
}

# The largest value NUMERIC(12,3) holds.
MAX_QUANTITY = Decimal("999999999.999")


class InvalidQuantityError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "invalid_quantity"


def to_exact_places(value: Decimal, places: int) -> Decimal | None:
    """``value`` with exactly ``places`` decimals, or None if that would change it.

    The caller must already have range-checked ``value``: quantising an unbounded number
    raises. Uses its own context, so the global one is neither consulted nor changed.
    Negative zero becomes zero.
    """
    with localcontext(Context(prec=40, rounding=ROUND_HALF_EVEN, traps=[InvalidOperation])):
        quantised = value.quantize(Decimal(1).scaleb(-places))
    if quantised != value:
        return None
    return quantised.copy_abs()


def validate_quantity(
    value: Decimal, unit: QuantityUnit, *, allow_zero: bool, field: str = "quantity"
) -> Decimal:
    """Return ``value`` at the unit's scale, or raise ``InvalidQuantityError``.

    Never rounds. ``value`` must be a ``Decimal`` or ``int``; anything else is a
    programming error (``TypeError``).
    """
    if isinstance(value, bool) or not isinstance(value, Decimal | int):
        raise TypeError(f"quantity must be Decimal or int, not {type(value).__name__}")
    value = Decimal(value)
    unit = QuantityUnit(unit)
    places = UNIT_DECIMAL_PLACES[unit]

    def error(rule: str, message: str, **extra: int) -> InvalidQuantityError:
        details = {"field": field, "unit": unit.value, "rule": rule, **extra}
        return InvalidQuantityError(message, details=details)

    # Order matters: never quantise before the value is known to be finite and in range.
    if not value.is_finite():
        raise error("not_finite", f"{field} must be a finite number")
    if value < 0:
        raise error("negative", f"{field} must not be negative")
    if value == 0 and not allow_zero:
        raise error("zero_not_allowed", f"{field} must be greater than zero")
    if value > MAX_QUANTITY:
        raise error("out_of_range", f"{field} must not exceed {MAX_QUANTITY}")
    result = to_exact_places(value, places)
    if result is None:
        message = (
            f"{field} in {unit.value} allows at most {places} decimal places"
            if places
            else f"{field} in {unit.value} must be a whole number"
        )
        raise error("too_many_decimal_places", message, max_decimal_places=places)
    return result
