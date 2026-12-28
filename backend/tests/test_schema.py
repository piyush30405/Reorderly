"""The schema at head matches the Phase 2 specification (3.1, 3.2) and the ORM models.

Runs on the migrations database. Alembic's drift comparison has two blind spots, so each is
covered explicitly here:

* it does not look at CHECK constraints (table or domain);
* it compares an index's name, columns or expression and uniqueness, but **not its access
  method or operator class**: with Alembic 1.20.1, a model declaring the trigram indexes as
  plain btree, or with another operator class, reports no difference. Every model index is
  therefore also compared with the real one by PostgreSQL's own normalised definition
  (``test_model_indexes_match_the_database_exactly``). Nothing is excluded from the drift
  check itself.
"""

import re
from collections.abc import Iterator

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import CheckConstraint, Connection, Engine, Index, create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.schema import CreateIndex

import app.modules.audit.models
import app.modules.auth.models
import app.modules.products.models  # noqa: F401
from app.shared.models import Base
from tests.conftest import run_alembic

TABLES = {
    "users",
    "refresh_token_families",
    "refresh_tokens",
    "login_attempts",
    "audit_logs",
    "product_categories",
    "products",
}

_UNITS = (
    "'PIECE'::character varying, 'PACK'::character varying, 'BOX'::character varying, "
    "'DOZEN'::character varying, 'KG'::character varying, 'GRAM'::character varying, "
    "'LITRE'::character varying, 'ML'::character varying"
)

# PostgreSQL's normalised form of the specification's CHECK constraints.
EXPECTED_CHECKS = {
    "ck_users_full_name_not_blank": "CHECK ((length(btrim((full_name)::text)) > 0))",
    "ck_users_email_normalised": "CHECK (((email)::text = lower(btrim((email)::text))))",
    "ck_refresh_token_families_revoked_reason_valid": (
        "CHECK (((revoked_reason)::text = ANY ((ARRAY['logout'::character varying, "
        "'replay_detected'::character varying, 'user_inactive'::character varying, "
        "'password_reset'::character varying])::text[])))"
    ),
    "ck_refresh_token_families_revocation": (
        "CHECK (((revoked_at IS NULL) = (revoked_reason IS NULL)))"
    ),
    # Revision 0003 (specification 3.2).
    "ck_product_categories_name_not_blank": "CHECK ((length(btrim((name)::text)) > 0))",
    "ck_product_categories_expiry_warning_days_range": (
        "CHECK (((expiry_warning_days >= 0) AND (expiry_warning_days <= 365)))"
    ),
    "ck_products_sku_format": "CHECK (((sku)::text ~ '^[A-Z0-9._-]{1,64}$'::text))",
    "ck_products_name_not_blank": "CHECK ((length(btrim((name)::text)) > 0))",
    "ck_products_unit_valid": f"CHECK (((unit)::text = ANY ((ARRAY[{_UNITS}])::text[])))",
    "ck_products_selling_price_non_negative": (
        "CHECK (((selling_price)::numeric >= (0)::numeric))"
    ),
    "ck_products_cost_price_non_negative": "CHECK (((cost_price)::numeric >= (0)::numeric))",
    "ck_products_reorder_level_not_nan": "CHECK ((reorder_level <> 'NaN'::numeric))",
    "ck_products_reorder_level_non_negative": "CHECK ((reorder_level >= (0)::numeric))",
    "ck_products_reorder_level_unit_precision": (
        "CHECK ((((unit)::text = ANY ((ARRAY['KG'::character varying, "
        "'LITRE'::character varying])::text[])) OR (reorder_level = trunc(reorder_level))))"
    ),
}

# The money_amount domain's constraints (ADR 0007). They belong to the domain, not to a
# table, so no model declares them: the migration's DDL is their only definition.
EXPECTED_DOMAIN_CHECKS = {
    "money_amount_finite": (
        "CHECK ((VALUE <> ALL (ARRAY['NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric])))"
    ),
    "money_amount_two_decimals": "CHECK ((VALUE = round(VALUE, 2)))",
    "money_amount_range": (
        "CHECK (((VALUE >= '-9999999999.99'::numeric) AND (VALUE <= 9999999999.99)))"
    ),
}

UUID_PK = ("uuid", None, False, "gen_random_uuid()")
CREATED = ("timestamptz", None, False, "now()")


def _col(udt: str, length: int | None = None, *, null: bool = False, default: str | None = None):
    return (udt, length, null, default)


EXPECTED_COLUMNS = {
    "users": {
        "id": UUID_PK,
        "full_name": _col("varchar", 120),
        "email": _col("varchar", 254),
        "password_hash": _col("text"),
        "role": _col("user_role"),
        "is_active": _col("bool", default="true"),
        "created_at": CREATED,
        "updated_at": CREATED,
    },
    "refresh_token_families": {
        "id": UUID_PK,
        "user_id": _col("uuid"),
        "expires_at": _col("timestamptz"),
        "revoked_at": _col("timestamptz", null=True),
        "revoked_reason": _col("varchar", 32, null=True),
        "created_at": CREATED,
    },
    "refresh_tokens": {
        "id": UUID_PK,
        "family_id": _col("uuid"),
        "token_hash": _col("bpchar", 64),
        "used_at": _col("timestamptz", null=True),
        "created_at": CREATED,
    },
    "login_attempts": {
        "id": UUID_PK,
        "email": _col("varchar", 254),
        "ip_address": _col("inet"),
        "attempted_at": CREATED,
        "failed_at": _col("timestamptz", null=True),
    },
    "audit_logs": {
        "id": UUID_PK,
        "user_id": _col("uuid", null=True),
        "action": _col("varchar", 64),
        "entity_type": _col("varchar", 64),
        "entity_id": _col("uuid", null=True),
        "old_values": _col("jsonb", null=True),
        "new_values": _col("jsonb", null=True),
        "reason": _col("text", null=True),
        "created_at": CREATED,
    },
    "product_categories": {
        "id": UUID_PK,
        "name": _col("varchar", 80),
        "expiry_warning_days": _col("int4"),
        "created_at": CREATED,
        "updated_at": CREATED,
    },
    "products": {
        "id": UUID_PK,
        "category_id": _col("uuid"),
        "sku": _col("varchar", 64),
        "name": _col("varchar", 200),
        "description": _col("text", null=True),
        "unit": _col("varchar", 16),
        # information_schema reports a domain column by its base type; the domain itself is
        # checked in test_money_and_quantity_columns_use_the_specified_types.
        "selling_price": _col("numeric"),
        "cost_price": _col("numeric"),
        "reorder_level": _col("numeric", default="0"),
        "is_active": _col("bool", default="true"),
        "created_at": CREATED,
        "updated_at": CREATED,
    },
}

# (table, column): (domain, numeric precision, numeric scale). Prices are the unscaled
# money_amount domain (ADR 0007), quantities NUMERIC(12,3) (ADR 0008 A3).
EXPECTED_NUMERIC_COLUMNS = {
    ("products", "selling_price"): ("money_amount", None, None),
    ("products", "cost_price"): ("money_amount", None, None),
    ("products", "reorder_level"): (None, 12, 3),
}

# name: (table, unique, columns in order). Includes the indexes behind PK and unique.
# An expression index (uq_product_categories_name_ci) has no plain columns, so this query
# cannot see it; EXPECTED_INDEX_DEFINITIONS covers it, and every other index, in full.
EXPECTED_INDEXES = {
    "pk_users": ("users", True, ["id"]),
    "pk_refresh_token_families": ("refresh_token_families", True, ["id"]),
    "pk_refresh_tokens": ("refresh_tokens", True, ["id"]),
    "pk_login_attempts": ("login_attempts", True, ["id"]),
    "pk_audit_logs": ("audit_logs", True, ["id"]),
    "uq_users_email": ("users", True, ["email"]),
    "uq_refresh_tokens_token_hash": ("refresh_tokens", True, ["token_hash"]),
    "ix_refresh_token_families_user_id": ("refresh_token_families", False, ["user_id"]),
    "ix_refresh_tokens_family_id": ("refresh_tokens", False, ["family_id"]),
    "ix_login_attempts_email_ip_time": (
        "login_attempts",
        False,
        ["email", "ip_address", "attempted_at"],
    ),
    "ix_audit_logs_entity": ("audit_logs", False, ["entity_type", "entity_id"]),
    "ix_audit_logs_user_time": ("audit_logs", False, ["user_id", "created_at"]),
    "ix_audit_logs_created_at": ("audit_logs", False, ["created_at"]),
    "pk_product_categories": ("product_categories", True, ["id"]),
    "pk_products": ("products", True, ["id"]),
    "uq_products_sku": ("products", True, ["sku"]),
    "ix_products_name": ("products", False, ["name"]),
    "ix_products_category_id": ("products", False, ["category_id"]),
    "ix_products_name_trgm": ("products", False, ["name"]),
    "ix_products_sku_trgm": ("products", False, ["sku"]),
}

# PostgreSQL's own definition of every index of revision 0003, including the access method
# and operator class, which neither the query above nor Alembic's drift check compares.
EXPECTED_INDEX_DEFINITIONS = {
    "pk_product_categories": (
        "CREATE UNIQUE INDEX pk_product_categories ON public.product_categories USING btree (id)"
    ),
    "uq_product_categories_name_ci": (
        "CREATE UNIQUE INDEX uq_product_categories_name_ci ON public.product_categories "
        "USING btree (lower((name)::text))"
    ),
    "pk_products": "CREATE UNIQUE INDEX pk_products ON public.products USING btree (id)",
    "uq_products_sku": "CREATE UNIQUE INDEX uq_products_sku ON public.products USING btree (sku)",
    "ix_products_name": "CREATE INDEX ix_products_name ON public.products USING btree (name)",
    "ix_products_category_id": (
        "CREATE INDEX ix_products_category_id ON public.products USING btree (category_id)"
    ),
    "ix_products_name_trgm": (
        "CREATE INDEX ix_products_name_trgm ON public.products USING gin (name gin_trgm_ops)"
    ),
    "ix_products_sku_trgm": (
        "CREATE INDEX ix_products_sku_trgm ON public.products USING gin (sku gin_trgm_ops)"
    ),
}

# name: (type, table, columns)
EXPECTED_KEY_CONSTRAINTS = {
    "pk_users": ("p", "users", ["id"]),
    "pk_refresh_token_families": ("p", "refresh_token_families", ["id"]),
    "pk_refresh_tokens": ("p", "refresh_tokens", ["id"]),
    "pk_login_attempts": ("p", "login_attempts", ["id"]),
    "pk_audit_logs": ("p", "audit_logs", ["id"]),
    "uq_users_email": ("u", "users", ["email"]),
    "uq_refresh_tokens_token_hash": ("u", "refresh_tokens", ["token_hash"]),
    "fk_refresh_token_families_user_id_users": ("f", "refresh_token_families", ["user_id"]),
    "fk_refresh_tokens_family_id_refresh_token_families": (
        "f",
        "refresh_tokens",
        ["family_id"],
    ),
    "fk_audit_logs_user_id_users": ("f", "audit_logs", ["user_id"]),
    "pk_product_categories": ("p", "product_categories", ["id"]),
    "pk_products": ("p", "products", ["id"]),
    "uq_products_sku": ("u", "products", ["sku"]),
    "fk_products_category_id_product_categories": ("f", "products", ["category_id"]),
}


@pytest.fixture
def connection(migrations_database_url: URL) -> Iterator[Connection]:
    run_alembic(migrations_database_url, "upgrade", "head")
    engine: Engine = create_engine(migrations_database_url)
    try:
        with engine.connect() as conn:
            yield conn
    finally:
        engine.dispose()


def test_orm_models_and_migrations_have_not_drifted(connection: Connection) -> None:
    context = MigrationContext.configure(
        connection, opts={"compare_type": True, "compare_server_default": True}
    )

    assert compare_metadata(context, Base.metadata) == []


def _check_definitions(connection: Connection) -> dict[str, str]:
    rows = connection.execute(
        text(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE contype = 'c' AND connamespace = 'public'::regnamespace"
        )
    )
    return {name: definition for name, definition in rows}


def _model_checks() -> list[CheckConstraint]:
    return [
        constraint
        for table in Base.metadata.sorted_tables
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    ]


def test_check_constraints_match_the_specification(connection: Connection) -> None:
    definitions = _check_definitions(connection)
    preparer = connection.dialect.identifier_preparer
    model_names = {preparer.format_constraint(check) for check in _model_checks()}

    # Every table CHECK is declared by a model; the domain's are not (they are no table's).
    assert set(EXPECTED_CHECKS) == model_names
    assert definitions == EXPECTED_CHECKS | EXPECTED_DOMAIN_CHECKS


def test_the_money_amount_domain_is_unscaled_numeric_and_nullable(connection: Connection) -> None:
    # Unscaled, so over-precise input reaches the check instead of being rounded first; the
    # domain allows NULL and negatives, which the columns restrict themselves (ADR 0007).
    row = connection.execute(
        text(
            "SELECT format_type(typbasetype, typtypmod), typnotnull FROM pg_type "
            "WHERE typname = 'money_amount' AND typtype = 'd' "
            "AND typnamespace = 'public'::regnamespace"
        )
    ).one()

    assert tuple(row) == ("numeric", False)


def test_model_check_expressions_match_the_database(connection: Connection) -> None:
    """Let PostgreSQL normalise each model's CHECK text and compare it with the real one."""
    preparer = connection.dialect.identifier_preparer
    for check in _model_checks():
        name = preparer.format_constraint(check)
        with connection.begin_nested() as savepoint:
            connection.execute(
                text(f"CREATE TEMPORARY TABLE check_probe (LIKE {check.table.name})")
            )
            connection.execute(
                text(f"ALTER TABLE check_probe ADD CONSTRAINT probe CHECK ({check.sqltext})")
            )
            normalised = connection.execute(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'probe' AND conrelid = 'check_probe'::regclass"
                )
            ).scalar_one()
            savepoint.rollback()

        assert normalised == EXPECTED_CHECKS[name], name


def test_columns_types_nullability_and_defaults(connection: Connection) -> None:
    rows = connection.execute(
        text(
            "SELECT table_name, column_name, udt_name, character_maximum_length, "
            "is_nullable, column_default FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name <> 'alembic_version'"
        )
    )
    columns: dict[str, dict[str, tuple]] = {}
    for table, column, udt, length, nullable, default in rows:
        columns.setdefault(table, {})[column] = (udt, length, nullable == "YES", default)

    assert set(columns) == TABLES
    assert columns == EXPECTED_COLUMNS


def test_money_and_quantity_columns_use_the_specified_types(connection: Connection) -> None:
    rows = connection.execute(
        text(
            "SELECT table_name, column_name, domain_name, numeric_precision, numeric_scale "
            "FROM information_schema.columns "
            "WHERE table_schema = 'public' AND data_type = 'numeric'"
        )
    )

    assert {(table, column): tuple(rest) for table, column, *rest in rows} == (
        EXPECTED_NUMERIC_COLUMNS
    )


def test_index_names_and_columns(connection: Connection) -> None:
    rows = connection.execute(
        text(
            """
            SELECT i.relname, t.relname, x.indisunique,
                   array_agg(a.attname::text ORDER BY k.position)
              FROM pg_index x
              JOIN pg_class i ON i.oid = x.indexrelid
              JOIN pg_class t ON t.oid = x.indrelid
              CROSS JOIN LATERAL unnest(x.indkey::int2[])
                   WITH ORDINALITY AS k(attnum, position)
              JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
             WHERE t.relnamespace = 'public'::regnamespace AND t.relname <> 'alembic_version'
             GROUP BY i.relname, t.relname, x.indisunique
            """
        )
    )
    indexes = {name: (table, unique, columns) for name, table, unique, columns in rows}

    assert indexes == EXPECTED_INDEXES


def test_catalogue_index_definitions_are_exact(connection: Connection) -> None:
    rows = connection.execute(
        text(
            "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' "
            "AND tablename IN ('product_categories', 'products')"
        )
    )

    assert dict(rows.all()) == EXPECTED_INDEX_DEFINITIONS


def _without_name_and_table(definition: str) -> str:
    """'CREATE [UNIQUE] INDEX name ON schema.table USING ...' -> 'CREATE [UNIQUE] INDEX
    USING ...', so a probe index can be compared with the real one."""
    normalised, count = re.subn(r"^(CREATE (?:UNIQUE )?INDEX) \S+ ON \S+ ", r"\1 ", definition)
    assert count == 1, definition
    return normalised


def _model_indexes() -> list[Index]:
    return [index for table in Base.metadata.sorted_tables for index in table.indexes]


def test_model_indexes_match_the_database_exactly(connection: Connection) -> None:
    """Closes Alembic's blind spot: build each model index on a copy of its table and let
    PostgreSQL compare the result with the real index, access method and operator class
    included."""
    real = dict(
        connection.execute(
            text(
                "SELECT i.relname, pg_get_indexdef(i.oid) FROM pg_index x "
                "JOIN pg_class i ON i.oid = x.indexrelid "
                "JOIN pg_class t ON t.oid = x.indrelid "
                "WHERE t.relnamespace = 'public'::regnamespace AND t.relname <> 'alembic_version' "
                # Indexes behind primary keys and unique constraints are compared as constraints.
                "AND NOT EXISTS (SELECT 1 FROM pg_constraint c WHERE c.conindid = x.indexrelid)"
            )
        ).all()
    )
    models = _model_indexes()
    assert {index.name for index in models} == set(real)

    for index in models:
        assert index.table is not None
        ddl = str(CreateIndex(index).compile(dialect=connection.dialect))
        probe_ddl = re.sub(
            rf"^(CREATE (?:UNIQUE )?INDEX) {index.name} ON {index.table.name} ",
            r"\1 index_probe_ix ON index_probe ",
            ddl,
        )
        assert probe_ddl != ddl, ddl
        with connection.begin_nested() as savepoint:
            connection.execute(
                text(f"CREATE TEMPORARY TABLE index_probe (LIKE {index.table.name})")
            )
            connection.execute(text(probe_ddl))
            probe = connection.execute(
                text("SELECT pg_get_indexdef('index_probe_ix'::regclass)")
            ).scalar_one()
            savepoint.rollback()

        assert _without_name_and_table(probe) == _without_name_and_table(real[index.name]), (
            index.name
        )


def test_primary_unique_and_foreign_key_names(connection: Connection) -> None:
    rows = connection.execute(
        text(
            """
            SELECT c.conname, c.contype::text, t.relname,
                   array_agg(a.attname::text ORDER BY k.position)
              FROM pg_constraint c
              JOIN pg_class t ON t.oid = c.conrelid
              CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, position)
              JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
             WHERE c.connamespace = 'public'::regnamespace AND c.contype IN ('p', 'u', 'f')
               AND t.relname <> 'alembic_version'
             GROUP BY c.conname, c.contype, t.relname
            """
        )
    )
    constraints = {name: (kind, table, columns) for name, kind, table, columns in rows}

    assert constraints == EXPECTED_KEY_CONSTRAINTS


def test_foreign_keys_restrict_deletes_and_point_at_the_right_keys(
    connection: Connection,
) -> None:
    rows = connection.execute(
        text(
            "SELECT conname, confdeltype::text, confrelid::regclass::text "
            "FROM pg_constraint "
            "WHERE contype = 'f' AND connamespace = 'public'::regnamespace"
        )
    )

    assert {name: (action, target) for name, action, target in rows} == {
        "fk_refresh_token_families_user_id_users": ("r", "users"),
        "fk_refresh_tokens_family_id_refresh_token_families": ("r", "refresh_token_families"),
        "fk_audit_logs_user_id_users": ("r", "users"),
        "fk_products_category_id_product_categories": ("r", "product_categories"),
    }


def test_user_role_enum_labels_and_order(connection: Connection) -> None:
    labels = connection.execute(
        text(
            "SELECT enumlabel FROM pg_enum WHERE enumtypid = 'user_role'::regtype "
            "ORDER BY enumsortorder"
        )
    ).scalars()

    assert list(labels) == ["OWNER", "INVENTORY_STAFF"]
