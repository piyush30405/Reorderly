"""Product service: view, create, edit, deactivate and reactivate (Phase 2 specification
sections 4, 5.4, 5.5 and 7; ADR 0006 A7, A11; ADR 0007; ADR 0008; M8 plan decisions D5, D6).

Listing and search are M8.4.

* Every change runs in one transaction, in ADR 0006's lock order: the owner lock (shared) and
  the owner re-check, then the product row ``FOR UPDATE``, then the write and its audit row.
  A product write takes a key-share lock on its category through the foreign key; nothing
  here locks two rows, so there is no deadlock cycle with category edits.
* Prices and ``reorder_level`` pass ``normalise_product_numbers`` with the **effective**
  values (on ``PATCH``, the stored ones for anything not sent), so a unit change re-checks
  the stored reorder level. Nothing is rounded.
* The database is the authority for SKU uniqueness, the category's existence and every
  value rule. A duplicate SKU is answered with the id of the product holding it, read after
  the rollback; anything ``map_product_error`` does not recognise stays a 500.
* Only changed fields are written and audited. A request that changes nothing writes no row
  and no audit entry (specification 5.5, 7).
"""

import uuid
from typing import Any

from sqlalchemy import Row, insert, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, NotFoundError, ServiceUnavailableError
from app.modules.audit import service as audit
from app.modules.audit.service import AuditAction
from app.modules.auth.owner import lock_and_recheck_owner
from app.modules.products.db_errors import is_sku_conflict, map_product_error
from app.modules.products.errors import SkuConflictError
from app.modules.products.models import Product, ProductCategory
from app.modules.products.schemas import (
    CategoryRef,
    ProductCreate,
    ProductRead,
    ProductUpdate,
    normalise_product_numbers,
)
from app.shared.quantities import QuantityUnit

ENTITY_TYPE = "product"

_PRODUCTS = Product.__table__
_CATEGORIES = ProductCategory.__table__
_EDITABLE = (
    "category_id",
    "sku",
    "name",
    "description",
    "unit",
    "selling_price",
    "cost_price",
    "reorder_level",
)
_ROW_COLUMNS = tuple(_PRODUCTS.c[name] for name in ("id", *_EDITABLE, "is_active"))
_READ_COLUMNS = (
    *_ROW_COLUMNS,
    _PRODUCTS.c.created_at,
    _PRODUCTS.c.updated_at,
    _CATEGORIES.c.name.label("category_name"),
)


def _values(row: Row[Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {field: getattr(row, field) for field in fields}


async def _read(session: AsyncSession, product_id: uuid.UUID) -> ProductRead | None:
    """The product with its category, in the caller's transaction. Takes no lock."""
    row = (
        await session.execute(
            select(*_READ_COLUMNS)
            .join(_CATEGORIES, _CATEGORIES.c.id == _PRODUCTS.c.category_id)
            .where(_PRODUCTS.c.id == product_id)
        )
    ).one_or_none()
    if row is None:
        return None
    fields = row._asdict()
    category = CategoryRef(id=fields.pop("category_id"), name=fields.pop("category_name"))
    return ProductRead(**fields, category=category)


async def _read_existing(session: AsyncSession, product_id: uuid.UUID) -> ProductRead:
    product = await _read(session, product_id)
    if product is None:  # read under the row lock (or just written), so it exists
        raise RuntimeError("product disappeared inside its own transaction")
    return product


async def _locked(session: AsyncSession, product_id: uuid.UUID) -> Row[Any]:
    """The product row, locked ``FOR UPDATE`` (lock 4 in ADR 0006), or 404."""
    row = (
        await session.execute(
            select(*_ROW_COLUMNS).where(_PRODUCTS.c.id == product_id).with_for_update()
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError("Product")
    return row


async def _write_error(session: AsyncSession, exc: DBAPIError, sku: str | None) -> AppError | None:
    """The API error for a failed product write (the transaction is already rolled back)."""
    if sku is not None and is_sku_conflict(exc):
        async with session.begin():
            holder = (
                await session.execute(select(_PRODUCTS.c.id).where(_PRODUCTS.c.sku == sku))
            ).scalar_one_or_none()
        if holder is None:
            # The product holding the SKU changed it in between. Nothing was written, so a
            # retry is safe (decision approved for M8.3).
            return ServiceUnavailableError()
        return SkuConflictError(holder)
    return map_product_error(exc)


async def get_product(session: AsyncSession, product_id: uuid.UUID) -> ProductRead:
    """Any product, active or inactive (specification 7)."""
    async with session.begin():
        product = await _read(session, product_id)
    if product is None:
        raise NotFoundError("Product")
    return product


async def create_product(
    session: AsyncSession, *, actor_id: uuid.UUID, body: ProductCreate
) -> ProductRead:
    """Create an active product and its ``product.created`` audit row, or nothing."""
    # No database access: invalid numbers are refused before any lock is taken.
    numbers = normalise_product_numbers(
        unit=body.unit,
        selling_price=body.selling_price,
        cost_price=body.cost_price,
        reorder_level=body.reorder_level,
    )
    values = {
        "category_id": body.category_id,
        "sku": body.sku,
        "name": body.name,
        "description": body.description,
        "unit": body.unit.value,
        **numbers.model_dump(),
    }
    try:
        async with session.begin():
            await lock_and_recheck_owner(session, actor_id)
            row = (
                await session.execute(insert(_PRODUCTS).values(**values).returning(*_ROW_COLUMNS))
            ).one()
            await audit.record(
                session,
                action=AuditAction.PRODUCT_CREATED,
                entity_type=ENTITY_TYPE,
                entity_id=row.id,
                actor_id=actor_id,
                new_values=_values(row, (*_EDITABLE, "is_active")),  # as stored
            )
            product = await _read_existing(session, row.id)
    except DBAPIError as exc:
        mapped = await _write_error(session, exc, body.sku)
        if mapped is None:
            raise
        raise mapped from None
    return product


async def update_product(
    session: AsyncSession, *, actor_id: uuid.UUID, product_id: uuid.UUID, body: ProductUpdate
) -> ProductRead:
    """Apply a PATCH to an active or inactive product; ``is_active`` is not editable here."""
    changes = body.changes()
    try:
        async with session.begin():
            await lock_and_recheck_owner(session, actor_id)
            before = _values(await _locked(session, product_id), _EDITABLE)
            effective = before | changes
            numbers = normalise_product_numbers(
                unit=QuantityUnit(effective["unit"]),
                selling_price=effective["selling_price"],
                cost_price=effective["cost_price"],
                reorder_level=effective["reorder_level"],
            )
            effective |= numbers.model_dump()
            # Decimals compare by value, so 12.5 against a stored 12.50 is no change.
            old_values, new_values = audit.changed_fields(before, effective)
            if new_values:
                row = (
                    await session.execute(
                        update(_PRODUCTS)
                        .where(_PRODUCTS.c.id == product_id)
                        .values(**new_values)
                        .returning(*_ROW_COLUMNS)
                    )
                ).one()
                # Audit what was stored (reorder_level "2.000", not the validator's "2").
                new_values = _values(row, tuple(new_values))
                await audit.record(
                    session,
                    action=AuditAction.PRODUCT_UPDATED,
                    entity_type=ENTITY_TYPE,
                    entity_id=product_id,
                    actor_id=actor_id,
                    old_values=old_values,
                    new_values=new_values,
                )
            product = await _read_existing(session, product_id)
    except DBAPIError as exc:
        mapped = await _write_error(session, exc, changes.get("sku"))
        if mapped is None:
            raise
        raise mapped from None
    return product


async def set_active(
    session: AsyncSession,
    *,
    actor_id: uuid.UUID,
    product_id: uuid.UUID,
    active: bool,
    reason: str | None,
) -> ProductRead:
    """Deactivate or reactivate (specification 7). Already in that state: 200, no audit."""
    try:
        async with session.begin():
            await lock_and_recheck_owner(session, actor_id)
            current = await _locked(session, product_id)
            if current.is_active != active:
                await session.execute(
                    update(_PRODUCTS).where(_PRODUCTS.c.id == product_id).values(is_active=active)
                )
                await audit.record(
                    session,
                    action=(
                        AuditAction.PRODUCT_REACTIVATED
                        if active
                        else AuditAction.PRODUCT_DEACTIVATED
                    ),
                    entity_type=ENTITY_TYPE,
                    entity_id=product_id,
                    actor_id=actor_id,
                    old_values={"is_active": current.is_active},
                    new_values={"is_active": active},
                    reason=reason,
                )
            product = await _read_existing(session, product_id)
    except DBAPIError as exc:
        mapped = map_product_error(exc)
        if mapped is None:
            raise
        raise mapped from None
    return product
