"""Catalogue errors (Phase 2 specification sections 4 and 7; M8 plan decisions D5, D7).

All of them use the standard error envelope (``app.core.errors``). Messages and details name
fields and rules only, never a submitted value; the one identifier returned is the id of an
existing product, which the owner needs in order to reactivate it instead of duplicating it.
"""

import uuid

from fastapi import status

from app.core.errors import AppError


class SkuConflictError(AppError):
    """The SKU belongs to another product, active or inactive (specification 7)."""

    status_code = status.HTTP_409_CONFLICT
    code = "sku_conflict"

    def __init__(self, existing_product_id: uuid.UUID) -> None:
        super().__init__(
            "Another product already uses this SKU. SKUs stay reserved after deactivation.",
            details={"field": "sku", "product_id": str(existing_product_id)},
        )


class CategoryNameConflictError(AppError):
    """Another category has the same name, ignoring case."""

    status_code = status.HTTP_409_CONFLICT
    code = "category_name_conflict"

    def __init__(self) -> None:
        super().__init__("A category with this name already exists.", details={"field": "name"})


class CategoryNotFoundError(AppError):
    """A product names a category that does not exist (decision D5): the request is invalid,
    so 422, not the 404 used for a missing resource in the path."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "category_not_found"

    def __init__(self) -> None:
        super().__init__("The selected category does not exist.", details={"field": "category_id"})


class InvalidFieldError(AppError):
    """A value the request schema accepts but a database rule refuses, reported in the same
    shape as FastAPI's own 422 ``validation_error``.

    Used as a backstop only: the schemas enforce the same rules first.
    """

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "validation_error"

    def __init__(self, field: str, message: str, rule: str) -> None:
        super().__init__(
            "Request validation failed",
            details=[{"location": ["body", field], "message": message, "type": rule}],
        )
