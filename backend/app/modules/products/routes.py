"""Catalogue endpoints (Phase 2 specification section 4). Routes stay thin: the rules,
transactions and audit live in the services.

Categories (M8.2) and products (M8.3; listing and search are M8.4): both roles read; only
owners change anything (ADR 0006 A7). Owners pass ``require_roles`` first, then the service
re-checks them inside the transaction (§5.5).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Depends, status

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

AnyUser = Annotated[
    AuthenticatedUser, Depends(require_roles(UserRole.OWNER, UserRole.INVENTORY_STAFF))
]
Owner = Annotated[AuthenticatedUser, Depends(require_roles(UserRole.OWNER))]

_READ_ERRORS = {status.HTTP_401_UNAUTHORIZED: {"description": "Not signed in"}}
_NOT_FOUND = {status.HTTP_404_NOT_FOUND: {"description": "No category has this id"}}
_CHANGE_ERRORS = {
    **_READ_ERRORS,
    status.HTTP_403_FORBIDDEN: {"description": "Only an owner can change categories"},
    status.HTTP_409_CONFLICT: {"description": "Another category has this name, ignoring case"},
    status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "A lock was not obtained in time"},
}

categories_router = APIRouter(
    prefix="/categories", tags=["categories"], route_class=DecimalJSONRoute
)


@categories_router.get("", response_model=list[CategoryRead], responses=_READ_ERRORS)
async def list_categories(_: AnyUser, session: SessionDep) -> list[CategoryRead]:
    return await categories.list_categories(session)


@categories_router.get(
    "/{category_id}", response_model=CategoryRead, responses=_READ_ERRORS | _NOT_FOUND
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


_PRODUCT_NOT_FOUND = {status.HTTP_404_NOT_FOUND: {"description": "No product has this id"}}
_PRODUCT_CHANGE_ERRORS = {
    **_READ_ERRORS,
    status.HTTP_403_FORBIDDEN: {"description": "Only an owner can change products"},
    status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "A lock was not obtained in time"},
}
_SKU_CONFLICT = {
    status.HTTP_409_CONFLICT: {"description": "Another product, active or not, has this SKU"}
}
# Deactivate and reactivate take an optional body: {"reason": "..."} or nothing at all.
OptionalStatusChange = Annotated[StatusChange | None, Body()]

products_router = APIRouter(prefix="/products", tags=["products"], route_class=DecimalJSONRoute)


@products_router.post(
    "",
    response_model=ProductRead,
    status_code=status.HTTP_201_CREATED,
    responses=_PRODUCT_CHANGE_ERRORS | _SKU_CONFLICT,
)
async def create_product(body: ProductCreate, owner: Owner, session: SessionDep) -> ProductRead:
    return await service.create_product(session, actor_id=owner.id, body=body)


@products_router.get(
    "/{product_id}", response_model=ProductRead, responses=_READ_ERRORS | _PRODUCT_NOT_FOUND
)
async def get_product(product_id: uuid.UUID, _: AnyUser, session: SessionDep) -> ProductRead:
    return await service.get_product(session, product_id)


@products_router.patch(
    "/{product_id}",
    response_model=ProductRead,
    responses=_PRODUCT_CHANGE_ERRORS | _SKU_CONFLICT | _PRODUCT_NOT_FOUND,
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
    responses=_PRODUCT_CHANGE_ERRORS | _PRODUCT_NOT_FOUND,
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
    responses=_PRODUCT_CHANGE_ERRORS | _PRODUCT_NOT_FOUND,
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
