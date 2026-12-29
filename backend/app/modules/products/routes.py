"""Catalogue endpoints (Phase 2 specification section 4). Routes stay thin: the rules,
transactions and audit live in the services.

Categories (M8.2): both roles read; only owners create and edit (ADR 0006 A7). Owners pass
``require_roles`` first, then the service re-checks them inside the transaction (§5.5).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.core.database import SessionDep
from app.core.json_body import DecimalJSONRoute
from app.modules.auth.dependencies import require_roles
from app.modules.auth.models import UserRole
from app.modules.auth.service import AuthenticatedUser
from app.modules.products import categories
from app.modules.products.schemas import CategoryCreate, CategoryRead, CategoryUpdate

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
