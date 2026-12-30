"""Catalogue endpoints (Phase 2 specification section 4). Routes stay thin: the rules,
transactions and audit live in the services.

Categories (M8.2) and products (M8.3; listing and search are M8.4): both roles read; only
owners change anything (ADR 0006 A7). Owners pass ``require_roles`` first, then the service
re-checks them inside the transaction (§5.5).
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, status
from pydantic import StringConstraints

from app.core.database import SessionDep
from app.core.json_body import DecimalJSONRoute
from app.modules.auth.dependencies import require_roles
from app.modules.auth.models import UserRole
from app.modules.auth.service import AuthenticatedUser
from app.modules.products import categories, service
from app.modules.products.schemas import (
    CategoryCreate,
    CategoryRead,
    CategoryUpdate,
    ProductCreate,
    ProductRead,
    ProductUpdate,
    StatusChange,
)
from app.modules.products.service import SEARCH_MAX_LENGTH, ProductStatus
from app.shared.pagination import Page, PaginationDep
from app.shared.schemas import ErrorResponse
from app.shared.text import SafeText

AnyUser = Annotated[
    AuthenticatedUser, Depends(require_roles(UserRole.OWNER, UserRole.INVENTORY_STAFF))
]
Owner = Annotated[AuthenticatedUser, Depends(require_roles(UserRole.OWNER))]


# OpenAPI documentation of the error responses, all in the standard envelope (ADR 0005). It
# documents what the handlers already return; it changes no behaviour. Declaring 422 here also
# replaces FastAPI's default validation-error schema, which is not the shape this API sends.
def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


_READ_ERRORS = {
    status.HTTP_401_UNAUTHORIZED: _error(
        "Not signed in, or the access token is invalid or expired (unauthorized, token_expired)"
    )
}
_INVALID = {
    status.HTTP_422_UNPROCESSABLE_CONTENT: _error("The request is invalid (validation_error)")
}
_OWNER_ERRORS = {
    status.HTTP_403_FORBIDDEN: _error("Signed in, but not an owner (forbidden)"),
    status.HTTP_503_SERVICE_UNAVAILABLE: _error(
        "A lock was not obtained in time; nothing changed, retry (service_unavailable)"
    ),
}
_NOT_FOUND = {status.HTTP_404_NOT_FOUND: _error("No category has this id (not_found)")}
_CHANGE_ERRORS = {
    **_READ_ERRORS,
    **_OWNER_ERRORS,
    **_INVALID,
    status.HTTP_409_CONFLICT: _error(
        "Another category has this name, ignoring case (category_name_conflict)"
    ),
}

categories_router = APIRouter(
    prefix="/categories", tags=["categories"], route_class=DecimalJSONRoute
)


@categories_router.get("", response_model=list[CategoryRead], responses=_READ_ERRORS)
async def list_categories(_: AnyUser, session: SessionDep) -> list[CategoryRead]:
    return await categories.list_categories(session)


@categories_router.get(
    "/{category_id}", response_model=CategoryRead, responses=_READ_ERRORS | _NOT_FOUND | _INVALID
)
async def get_category(category_id: uuid.UUID, _: AnyUser, session: SessionDep) -> CategoryRead:
    return await categories.get_category(session, category_id)


@categories_router.post(
    "", response_model=CategoryRead, status_code=status.HTTP_201_CREATED, responses=_CHANGE_ERRORS
)
async def create_category(body: CategoryCreate, owner: Owner, session: SessionDep) -> CategoryRead:
    return await categories.create_category(session, actor_id=owner.id, body=body)


@categories_router.patch(
    "/{category_id}", response_model=CategoryRead, responses=_CHANGE_ERRORS | _NOT_FOUND
)
async def update_category(
    category_id: uuid.UUID, body: CategoryUpdate, owner: Owner, session: SessionDep
) -> CategoryRead:
    return await categories.update_category(
        session, actor_id=owner.id, category_id=category_id, body=body
    )


_PRODUCT_NOT_FOUND = {status.HTTP_404_NOT_FOUND: _error("No product has this id (not_found)")}
_PRODUCT_INVALID = {
    status.HTTP_422_UNPROCESSABLE_CONTENT: _error(
        "The request is invalid (validation_error, invalid_price, invalid_quantity or "
        "category_not_found)"
    )
}
_PRODUCT_CHANGE_ERRORS = {**_READ_ERRORS, **_OWNER_ERRORS}
_SKU_CONFLICT = {
    status.HTTP_409_CONFLICT: _error(
        "Another product, active or not, has this SKU (sku_conflict, with its product_id)"
    )
}
# Deactivate and reactivate take an optional body: {"reason": "..."} or nothing at all.
OptionalStatusChange = Annotated[StatusChange | None, Body()]

products_router = APIRouter(prefix="/products", tags=["products"], route_class=DecimalJSONRoute)

StatusQuery = Annotated[ProductStatus, Query()]
# Trimmed first, then 1..200 characters; NUL and lone surrogates are a 422, not a 500.
SearchQuery = Annotated[
    str,
    Query(),
    StringConstraints(strip_whitespace=True, min_length=1, max_length=SEARCH_MAX_LENGTH),
    *SafeText.__metadata__,
]


# The two list routes come before "/{product_id}", which would otherwise take "search" as an id.
@products_router.get("", response_model=Page[ProductRead], responses=_READ_ERRORS | _INVALID)
async def list_products(
    _: AnyUser,
    session: SessionDep,
    page: PaginationDep,
    status: StatusQuery = "active",
    category_id: Annotated[uuid.UUID | None, Query()] = None,
) -> Page[ProductRead]:
    return await service.list_products(session, page=page, status=status, category_id=category_id)


@products_router.get("/search", response_model=Page[ProductRead], responses=_READ_ERRORS | _INVALID)
async def search_products(
    q: SearchQuery,
    _: AnyUser,
    session: SessionDep,
    page: PaginationDep,
    status: StatusQuery = "active",
) -> Page[ProductRead]:
    return await service.search_products(session, q=q, page=page, status=status)


@products_router.post(
    "",
    response_model=ProductRead,
    status_code=status.HTTP_201_CREATED,
    responses=_PRODUCT_CHANGE_ERRORS | _SKU_CONFLICT | _PRODUCT_INVALID,
)
async def create_product(body: ProductCreate, owner: Owner, session: SessionDep) -> ProductRead:
    return await service.create_product(session, actor_id=owner.id, body=body)


@products_router.get(
    "/{product_id}",
    response_model=ProductRead,
    responses=_READ_ERRORS | _PRODUCT_NOT_FOUND | _INVALID,
)
async def get_product(product_id: uuid.UUID, _: AnyUser, session: SessionDep) -> ProductRead:
    return await service.get_product(session, product_id)


@products_router.patch(
    "/{product_id}",
    response_model=ProductRead,
    responses=_PRODUCT_CHANGE_ERRORS | _SKU_CONFLICT | _PRODUCT_NOT_FOUND | _PRODUCT_INVALID,
)
async def update_product(
    product_id: uuid.UUID, body: ProductUpdate, owner: Owner, session: SessionDep
) -> ProductRead:
    return await service.update_product(
        session, actor_id=owner.id, product_id=product_id, body=body
    )


@products_router.post(
    "/{product_id}/deactivate",
    response_model=ProductRead,
    responses=_PRODUCT_CHANGE_ERRORS | _PRODUCT_NOT_FOUND | _INVALID,
)
async def deactivate_product(
    product_id: uuid.UUID, owner: Owner, session: SessionDep, body: OptionalStatusChange = None
) -> ProductRead:
    return await service.set_active(
        session,
        actor_id=owner.id,
        product_id=product_id,
        active=False,
        reason=body.reason if body else None,
    )


@products_router.post(
    "/{product_id}/reactivate",
    response_model=ProductRead,
    responses=_PRODUCT_CHANGE_ERRORS | _PRODUCT_NOT_FOUND | _INVALID,
)
async def reactivate_product(
    product_id: uuid.UUID, owner: Owner, session: SessionDep, body: OptionalStatusChange = None
) -> ProductRead:
    return await service.set_active(
        session,
        actor_id=owner.id,
        product_id=product_id,
        active=True,
        reason=body.reason if body else None,
    )
