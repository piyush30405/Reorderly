"""Price validation (docs/adr/0007): user-entered prices are rejected, never rounded."""

from decimal import Decimal

from fastapi import status

from app.core.errors import AppError
from app.shared.quantities import to_exact_places

MAX_PRICE = Decimal("9999999999.99")
PRICE_DECIMAL_PLACES = 2


class InvalidPriceError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "invalid_price"


def validate_price(value: Decimal, *, field: str = "price") -> Decimal:
    """Return ``value`` with exactly 2 decimal places, or raise ``InvalidPriceError``.

    ``value`` must be a ``Decimal`` or ``int``; anything else is a programming error
    (``TypeError``).
    """
    if isinstance(value, bool) or not isinstance(value, Decimal | int):
        raise TypeError(f"price must be Decimal or int, not {type(value).__name__}")
    value = Decimal(value)

    def error(rule: str, message: str) -> InvalidPriceError:
        return InvalidPriceError(message, details={"field": field, "rule": rule})

    # Order matters: never quantise before the value is known to be finite and in range.
    if not value.is_finite():
        raise error("not_finite", f"{field} must be a finite number")
    if value < 0:
        raise error("negative", f"{field} must not be negative")
    if value > MAX_PRICE:
        raise error("out_of_range", f"{field} must not exceed {MAX_PRICE}")
    result = to_exact_places(value, PRICE_DECIMAL_PLACES)
    if result is None:
        raise error(
            "too_many_decimal_places",
            f"{field} allows at most {PRICE_DECIMAL_PLACES} decimal places",
        )
    return result
