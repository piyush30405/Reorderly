"""Exact JSON number parsing for request bodies (docs/adr/0008).

The standard parser turns JSON numbers into ``float``, so ``12.340000000000000001`` would
silently become ``12.34`` before any validator saw it. Routers use ``DecimalJSONRoute``,
which parses non-integer numbers as ``Decimal`` (FastAPI's "custom Request and APIRoute
class" pattern). Every parsing failure surfaces as ``json.JSONDecodeError``, which FastAPI
reports as 422 ``validation_error``, never as a 500.
"""

import json
import math
from collections.abc import Callable, Coroutine
from decimal import Decimal
from typing import Any, NoReturn

from fastapi import Request, Response
from fastapi.routing import APIRoute

# Bounds both the text length and the exponent of a non-integer number; it matches Python's
# default digit limit for integer literals. Without it a few bytes such as "1e100000000"
# would make Pydantic build an enormous integer when the target field is an int.
MAX_NUMBER_MAGNITUDE = 4300


def _parse_decimal(text: str) -> Decimal:
    if len(text) > MAX_NUMBER_MAGNITUDE:
        raise ValueError("Number is too long")
    # Keep the documented contract (ADR 0008): a number literal beyond the floating-point
    # range, such as 1e400, was always rejected with 422 validation_error, because the
    # standard parser turned it into infinity. Numbers inside that range are kept exact.
    if math.isinf(float(text)):
        raise ValueError("Number is out of range")
    value = Decimal(text)  # raises ArithmeticError for an unrepresentable exponent
    if abs(value.adjusted()) >= MAX_NUMBER_MAGNITUDE:  # that many digits or more
        raise ValueError("Number is out of range")
    return value


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not valid JSON")


class DecimalJSONRequest(Request):
    async def json(self) -> Any:
        if not hasattr(self, "_json"):
            body = await self.body()
            try:
                self._json = json.loads(
                    body, parse_float=_parse_decimal, parse_constant=_reject_constant
                )
            # A body that is not valid UTF-8 keeps FastAPI's own response (400 bad_request).
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise
            except (ValueError, ArithmeticError, RecursionError) as exc:
                raise json.JSONDecodeError("Unsupported JSON value", "", 0) from exc
        return self._json


class DecimalJSONRoute(APIRoute):
    """Route class for every ``APIRouter`` in the application."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def decimal_json_handler(request: Request) -> Response:
            return await handler(DecimalJSONRequest(request.scope, request.receive))

        return decimal_json_handler
