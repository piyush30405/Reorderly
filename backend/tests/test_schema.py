"""The schema at head matches the Phase 2 specification (3.1) and the ORM models.

Runs on the migrations database. Alembic's drift comparison does not look at CHECK
constraints, so they are verified explicitly here.
"""

from collections.abc import Iterator

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import CheckConstraint, Connection, Engine, create_engine, text
from sqlalchemy.engine import URL

import app.modules.audit.models
import app.modules.auth.models  # noqa: F401
from app.shared.models import Base
from tests.conftest import run_alembic

TABLES = {
    "users",
    "refresh_token_families",
    "refresh_tokens",
    "login_attempts",
    "audit_logs",
}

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
}

# name: (table, unique, columns in order). Includes the indexes behind PK and unique.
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

    assert set(definitions) == set(EXPECTED_CHECKS) == model_names
    assert definitions == EXPECTED_CHECKS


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
    }


def test_user_role_enum_labels_and_order(connection: Connection) -> None:
    labels = connection.execute(
        text(
            "SELECT enumlabel FROM pg_enum WHERE enumtypid = 'user_role'::regtype "
            "ORDER BY enumsortorder"
        )
    ).scalars()

    assert list(labels) == ["OWNER", "INVENTORY_STAFF"]
