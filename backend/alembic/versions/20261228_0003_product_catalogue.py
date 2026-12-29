"""Product catalogue: the money_amount domain, product categories (seeded) and products.

Creates the ``pg_trgm`` extension (if missing), the ``money_amount`` domain, and the tables
``product_categories`` and ``products`` (Phase 2 specification 3.2), and seeds the six
categories with the SRS FR-07 expiry warning windows.

**Explicit technical deviation from SRS 6.2** (approved by the project owner 2026-12-21;
ADR 0007; specification 3.4): ``products.selling_price`` and ``products.cost_price`` use the
``money_amount`` domain over unscaled ``numeric`` instead of ``NUMERIC(12,2)``. Precision
(2 decimal places) and range (+/-9,999,999,999.99) are unchanged, but over-precise, NaN and
infinite values are **rejected instead of silently rounded**. The SRS itself is not modified.
Other deviations recorded in specification 3.4: ``product_categories.updated_at``,
case-insensitive unique category names, and ``products.reorder_level`` defaulting to 0.

**Addition beyond specification 3.2** (approved by the project owner 2026-12-28, M7 review
finding P2-1): ``ck_products_sku_format`` enforces at database level the SKU form the
specification's field rules already require of the service (section 4: trimmed, upper-cased,
1-64 characters from ``A-Z 0-9 . _ -``), as a backstop like the price and quantity checks.

``pg_trgm`` (specification 3.3): a preflight checks that the extension is available and
aborts with an explanation if not; a privilege error on ``CREATE EXTENSION`` is re-raised
with an explanation. The trigram indexes are never skipped. Everything runs in this
revision's transaction, so a failure leaves the database exactly at ``0002``.

Downgrade drops the tables and the domain but leaves ``pg_trgm`` installed: it may predate
this revision, holds no data, and dropping a shared extension could break other objects.

Every constraint is named explicitly, following app/shared/models.py.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-28
"""

from collections.abc import Sequence

from alembic import context, op
from sqlalchemy.exc import DBAPIError

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# --- pg_trgm (specification 3.3); the exact messages are part of the specification ---------

PG_TRGM_AVAILABLE_SQL = "SELECT 1 FROM pg_available_extensions WHERE name = 'pg_trgm'"
CREATE_PG_TRGM_SQL = "CREATE EXTENSION IF NOT EXISTS pg_trgm"
# The schema pg_trgm is installed in, already quoted as an identifier by PostgreSQL itself.
PG_TRGM_SCHEMA_SQL = (
    "SELECT quote_ident(n.nspname) FROM pg_extension e "
    "JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'pg_trgm'"
)
INSUFFICIENT_PRIVILEGE = "42501"

PG_TRGM_UNAVAILABLE_MESSAGE = (
    "PostgreSQL extension pg_trgm is not available on this server. Install the contrib "
    "package (for example postgresql-contrib) or use an image that includes it, then re-run "
    "`alembic upgrade head`."
)
PG_TRGM_PRIVILEGE_MESSAGE = (
    "Could not create extension pg_trgm: the migration role needs CREATE privilege on the "
    "database (pg_trgm is a trusted extension since PostgreSQL 13)."
)


class PgTrgmUnavailableError(RuntimeError):
    """The server has no pg_trgm extension to install."""


class PgTrgmPrivilegeError(RuntimeError):
    """The migration role may not create the pg_trgm extension."""


def _create_pg_trgm() -> str:
    """Make sure pg_trgm is installed; return its ``gin_trgm_ops`` operator class.

    The operator class is qualified with the extension's schema, so the trigram indexes work
    even when pg_trgm was installed earlier into a schema outside the search path.
    """
    if context.is_offline_mode():
        # Generating SQL only (alembic upgrade --sql): there is no server to check.
        op.execute(CREATE_PG_TRGM_SQL)
        # shortcut: offline SQL cannot ask where pg_trgm lives, so it relies on the search
        # path, as an unqualified name does; run online when pg_trgm is outside it.
        return "gin_trgm_ops"
    bind = op.get_bind()
    if bind.exec_driver_sql(PG_TRGM_AVAILABLE_SQL).scalar() is None:
        raise PgTrgmUnavailableError(PG_TRGM_UNAVAILABLE_MESSAGE)
    try:
        bind.exec_driver_sql(CREATE_PG_TRGM_SQL)
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == INSUFFICIENT_PRIVILEGE:
            raise PgTrgmPrivilegeError(PG_TRGM_PRIVILEGE_MESSAGE) from exc
        raise
    schema = bind.exec_driver_sql(PG_TRGM_SCHEMA_SQL).scalar_one()
    return f"{schema}.gin_trgm_ops"


def _execute_raw(sql: str) -> None:
    """Run DDL exactly as written, for SQL containing a looked-up (quoted) schema name.

    ``op.execute`` parses ``:name`` as a bind parameter, even inside a quoted identifier such
    as ``":probe"``. A plain ``exec_driver_sql`` still lets psycopg treat ``%`` as a
    placeholder (``"%s"`` silently became ``"$1"``). With ``no_parameters`` the driver gets
    the statement alone, so neither character is interpreted.
    """
    if context.is_offline_mode():
        op.execute(sql)  # offline output never contains a looked-up schema name
    else:
        op.get_bind().exec_driver_sql(sql, execution_options={"no_parameters": True})


def upgrade() -> None:
    trigram_ops = _create_pg_trgm()

    # Price domain (ADR 0007): rejects NaN/infinity and over-precise values instead of
    # rounding them. Allows negatives (future refunds); columns add their own ">= 0".
    op.execute(
        """
        CREATE DOMAIN money_amount AS numeric
          CONSTRAINT money_amount_finite
            CHECK (VALUE NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric))
          CONSTRAINT money_amount_two_decimals
            CHECK (VALUE = round(VALUE, 2))
          CONSTRAINT money_amount_range
            CHECK (VALUE BETWEEN -9999999999.99 AND 9999999999.99)
        """
    )
    op.execute(
        """
        CREATE TABLE product_categories (
            id                  uuid        NOT NULL DEFAULT gen_random_uuid(),
            name                varchar(80) NOT NULL,
            expiry_warning_days integer     NOT NULL,
            created_at          timestamptz NOT NULL DEFAULT now(),
            updated_at          timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT pk_product_categories PRIMARY KEY (id),
            CONSTRAINT ck_product_categories_name_not_blank CHECK (length(btrim(name)) > 0),
            CONSTRAINT ck_product_categories_expiry_warning_days_range
                CHECK (expiry_warning_days BETWEEN 0 AND 365)
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_product_categories_name_ci ON product_categories (lower(name))"
    )
    # SRS FR-07 initial warning windows; owners can change them later.
    op.execute(
        """
        INSERT INTO product_categories (name, expiry_warning_days) VALUES
          ('Dairy', 2),
          ('Bakery', 1),
          ('Fruits and vegetables', 2),
          ('Packaged food', 7),
          ('Frozen food', 14),
          ('Other', 7)
        """
    )
    op.execute(
        """
        CREATE TABLE products (
            id            uuid          NOT NULL DEFAULT gen_random_uuid(),
            category_id   uuid          NOT NULL,
            sku           varchar(64)   NOT NULL,
            name          varchar(200)  NOT NULL,
            description   text          NULL,
            unit          varchar(16)   NOT NULL,
            selling_price money_amount  NOT NULL,
            cost_price    money_amount  NOT NULL,
            reorder_level numeric(12,3) NOT NULL DEFAULT 0,
            is_active     boolean       NOT NULL DEFAULT true,
            created_at    timestamptz   NOT NULL DEFAULT now(),
            updated_at    timestamptz   NOT NULL DEFAULT now(),
            CONSTRAINT pk_products PRIMARY KEY (id),
            CONSTRAINT fk_products_category_id_product_categories
                FOREIGN KEY (category_id) REFERENCES product_categories (id)
                ON DELETE RESTRICT,
            CONSTRAINT uq_products_sku UNIQUE (sku),
            -- The normalised SKU form (specification 4 "Field rules": trimmed, upper-cased,
            -- 1-64 characters from A-Z 0-9 . _ -), so case or space variants of one SKU
            -- can never coexist, whatever code path writes them.
            CONSTRAINT ck_products_sku_format CHECK (sku ~ '^[A-Z0-9._-]{1,64}$'),
            CONSTRAINT ck_products_name_not_blank CHECK (length(btrim(name)) > 0),
            CONSTRAINT ck_products_unit_valid
                CHECK (unit IN ('PIECE', 'PACK', 'BOX', 'DOZEN', 'KG', 'GRAM', 'LITRE', 'ML')),
            CONSTRAINT ck_products_selling_price_non_negative CHECK (selling_price >= 0),
            CONSTRAINT ck_products_cost_price_non_negative CHECK (cost_price >= 0),
            -- PostgreSQL treats NaN >= 0 and NaN = trunc(NaN) as true (ADR 0008).
            CONSTRAINT ck_products_reorder_level_not_nan
                CHECK (reorder_level <> 'NaN'::numeric),
            CONSTRAINT ck_products_reorder_level_non_negative CHECK (reorder_level >= 0),
            CONSTRAINT ck_products_reorder_level_unit_precision
                CHECK (unit IN ('KG', 'LITRE') OR reorder_level = trunc(reorder_level))
        )
        """
    )
    op.execute("CREATE INDEX ix_products_name ON products (name)")
    op.execute("CREATE INDEX ix_products_category_id ON products (category_id)")
    _execute_raw(f"CREATE INDEX ix_products_name_trgm ON products USING gin (name {trigram_ops})")
    _execute_raw(f"CREATE INDEX ix_products_sku_trgm ON products USING gin (sku {trigram_ops})")


def downgrade() -> None:
    # Indexes and constraints go with their tables. pg_trgm stays installed (see above).
    op.execute("DROP TABLE products")
    op.execute("DROP TABLE product_categories")
    op.execute("DROP DOMAIN money_amount")
