"""Product categories and products (SRS 6.2; Phase 2 specification 3.2).

The schema is created by migration ``0003``; these models must mirror its DDL (the schema
tests compare them). There are deliberately no ORM relationships, so nothing can lazy-load in
async code.

Prices use the ``money_amount`` domain (``app.shared.types.Money``, ADR 0007) and
``reorder_level`` is ``NUMERIC(12,3)`` (ADR 0008 A3). The database constraints are a
backstop: services validate prices and quantities first (``validate_price``,
``validate_quantity``).
"""

import uuid
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.models import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.shared.types import Money, Quantity

# The units ADR 0008 A1 allows, in the order of the CHECK constraint (specification 3.2).
# A test keeps this equal to app.shared.quantities.QuantityUnit.
PRODUCT_UNITS = ("PIECE", "PACK", "BOX", "DOZEN", "KG", "GRAM", "LITRE", "ML")
# Units whose quantities may have decimals (ADR 0008 A2); all others are whole numbers.
FRACTIONAL_UNITS = ("KG", "LITRE")
# A normalised SKU: 1-64 characters from A-Z 0-9 . _ - (specification 4 "Field rules").
# PostgreSQL regular expression for ck_products_sku_format; case-sensitive.
SKU_PATTERN = "^[A-Z0-9._-]{1,64}$"
# The one wording of that rule, used by the request schema and the database-error backstop.
SKU_FORMAT_MESSAGE = "SKU must be 1-64 characters from A-Z, 0-9, '.', '_' and '-'"


def _sql_list(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


class ProductCategory(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A category and its FreshGuard expiry warning window. Seeded by migration 0003."""

    __tablename__ = "product_categories"
    __table_args__ = (
        CheckConstraint("length(btrim(name)) > 0", name="name_not_blank"),
        CheckConstraint("expiry_warning_days BETWEEN 0 AND 365", name="expiry_warning_days_range"),
    )

    name: Mapped[str] = mapped_column(String(80), nullable=False)
    expiry_warning_days: Mapped[int] = mapped_column(Integer, nullable=False)


# Case-insensitive uniqueness: "Dairy" and "dairy" cannot both exist (specification 3.4).
Index("uq_product_categories_name_ci", func.lower(ProductCategory.name), unique=True)


class Product(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A catalogue product. Never deleted: deactivated instead (specification 7)."""

    __tablename__ = "products"
    __table_args__ = (
        UniqueConstraint("sku"),
        # The normalised SKU form (specification 4 "Field rules"); the service normalises
        # first, this is the database backstop.
        CheckConstraint(f"sku ~ '{SKU_PATTERN}'", name="sku_format"),
        CheckConstraint("length(btrim(name)) > 0", name="name_not_blank"),
        CheckConstraint(f"unit IN ({_sql_list(PRODUCT_UNITS)})", name="unit_valid"),
        CheckConstraint("selling_price >= 0", name="selling_price_non_negative"),
        CheckConstraint("cost_price >= 0", name="cost_price_non_negative"),
        # NaN passes the other two: PostgreSQL treats NaN >= 0 and NaN = trunc(NaN) as true.
        CheckConstraint("reorder_level <> 'NaN'::numeric", name="reorder_level_not_nan"),
        CheckConstraint("reorder_level >= 0", name="reorder_level_non_negative"),
        CheckConstraint(
            f"unit IN ({_sql_list(FRACTIONAL_UNITS)}) OR reorder_level = trunc(reorder_level)",
            name="reorder_level_unit_precision",
        ),
        Index("ix_products_name", "name"),  # SRS 8.2
        Index("ix_products_category_id", "category_id"),  # SRS 8.2
        # Substring search on name and SKU (pg_trgm, specification 3.3).
        Index(
            "ix_products_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
        Index(
            "ix_products_sku_trgm",
            "sku",
            postgresql_using="gin",
            postgresql_ops={"sku": "gin_trgm_ops"},
        ),
    )

    category_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("product_categories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    unit: Mapped[str] = mapped_column(String(16), nullable=False)
    selling_price: Mapped[Decimal] = mapped_column(Money, nullable=False)
    cost_price: Mapped[Decimal] = mapped_column(Money, nullable=False)
    reorder_level: Mapped[Decimal] = mapped_column(
        Quantity, nullable=False, server_default=text("0")
    )
    is_active: Mapped[bool] = mapped_column(nullable=False, server_default=text("true"))
