"""Category service: list, view, create and edit (Phase 2 specification sections 4, 5.4, 5.5;
ADR 0006 A7, A11; M8 plan decisions D2-D4).

* Reads are open to both roles and take no locks.
* Every change runs in one transaction, in ADR 0006's lock order: the owner lock (shared) and
  the owner re-check, then the category row ``FOR UPDATE``, then the write and its audit row.
  The audit row commits or rolls back with the change.
* The database is the authority for duplicate names (``uq_product_categories_name_ci``) and
  for the value rules: a refused write is mapped by ``map_category_error``, and anything it
  does not recognise is re-raised as a 500 rather than disguised as a client error.
* A missing category in the URL is a 404 ``not_found``. (422 ``category_not_found`` is for a
  product's ``category_id``, decision D5, and is not used here.)
"""

import uuid
from typing import Any

from sqlalchemy import Row, insert, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.modules.audit import service as audit
from app.modules.audit.service import AuditAction
from app.modules.auth.owner import lock_and_recheck_owner
from app.modules.products.db_errors import map_category_error
from app.modules.products.models import ProductCategory
from app.modules.products.schemas import CategoryCreate, CategoryRead, CategoryUpdate

ENTITY_TYPE = "category"

_TABLE = ProductCategory.__table__
_READ_COLUMNS = (
    _TABLE.c.id,
    _TABLE.c.name,
    _TABLE.c.expiry_warning_days,
    _TABLE.c.created_at,
    _TABLE.c.updated_at,
)
_EDITABLE = ("name", "expiry_warning_days")


def _read(row: Row[Any]) -> CategoryRead:
    return CategoryRead.model_validate(row._asdict())


def _editable(row: Row[Any]) -> dict[str, Any]:
    return {field: getattr(row, field) for field in _EDITABLE}


async def list_categories(session: AsyncSession) -> list[CategoryRead]:
    """Every category, in the fixed order ``name, id`` (no pagination, decision D4)."""
    async with session.begin():
        rows = await session.execute(select(*_READ_COLUMNS).order_by(_TABLE.c.name, _TABLE.c.id))
        return [_read(row) for row in rows]


async def get_category(session: AsyncSession, category_id: uuid.UUID) -> CategoryRead:
    async with session.begin():
        row = (
            await session.execute(select(*_READ_COLUMNS).where(_TABLE.c.id == category_id))
        ).one_or_none()
    if row is None:
        raise NotFoundError("Category")
    return _read(row)


async def create_category(
    session: AsyncSession, *, actor_id: uuid.UUID, body: CategoryCreate
) -> CategoryRead:
    """Create a category and its ``category.created`` audit row, or nothing."""
    try:
        async with session.begin():
            await lock_and_recheck_owner(session, actor_id)
            row = (
                await session.execute(
                    insert(_TABLE)
                    .values(name=body.name, expiry_warning_days=body.expiry_warning_days)
                    .returning(*_READ_COLUMNS)
                )
            ).one()
            await audit.record(
                session,
                action=AuditAction.CATEGORY_CREATED,
                entity_type=ENTITY_TYPE,
                entity_id=row.id,
                actor_id=actor_id,
                new_values=_editable(row),
            )
    except DBAPIError as exc:
        mapped = map_category_error(exc)
        if mapped is None:
            raise
        raise mapped from None
    return _read(row)


async def update_category(
    session: AsyncSession, *, actor_id: uuid.UUID, category_id: uuid.UUID, body: CategoryUpdate
) -> CategoryRead:
    """Apply a PATCH. Only changed fields are written and audited; no change, no audit row.

    The request is merged with the stored values first, so the result and the audit diff are
    about the effective category, not the request (specification 4). The two fields have no
    rule linking them; the database checks the effective row when it is written.
    """
    try:
        async with session.begin():
            await lock_and_recheck_owner(session, actor_id)
            current = (
                await session.execute(
                    select(*_READ_COLUMNS).where(_TABLE.c.id == category_id).with_for_update()
                )
            ).one_or_none()
            if current is None:
                raise NotFoundError("Category")
            before = _editable(current)
            old_values, new_values = audit.changed_fields(before, before | body.changes())
            if not new_values:
                return _read(current)  # nothing changes: no write, no audit row (A11)
            row = (
                await session.execute(
                    update(_TABLE)
                    .where(_TABLE.c.id == category_id)
                    .values(**new_values)
                    .returning(*_READ_COLUMNS)
                )
            ).one()
            await audit.record(
                session,
                action=AuditAction.CATEGORY_UPDATED,
                entity_type=ENTITY_TYPE,
                entity_id=category_id,
                actor_id=actor_id,
                old_values=old_values,
                new_values=new_values,
            )
    except DBAPIError as exc:
        mapped = map_category_error(exc)
        if mapped is None:
            raise
        raise mapped from None
    return _read(row)
