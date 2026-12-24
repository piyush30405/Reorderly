"""The audit service writes in the caller's transaction and never stores secrets."""

import subprocess
import sys
import uuid
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from ipaddress import ip_address
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import security
from app.core.config import Settings
from app.core.migrations import BACKEND_ROOT
from app.modules.audit import service
from app.modules.audit.service import (
    ALLOWED_KEYS,
    REASON_ACTIONS,
    AuditAction,
    changed_fields,
    is_secret_key,
    record,
)
from app.modules.auth.models import User, UserRole
from app.shared.quantities import QuantityUnit

JWT = security.create_access_token(
    user_id=uuid.uuid4(),
    role="OWNER",
    settings=Settings(
        environment="test",
        database_url="postgresql+psycopg://u:p@db:5432/reorderly_test",
        jwt_secret_key="unit-test-signing-key-0123456789abcdef",
    ),
).token
ARGON2_HASH = security.hash_password_sync("correct horse battery staple")


def _committed(engine: Engine, column: str = "action") -> list[Any]:
    """What a separate connection can see in audit_logs."""
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT {column} FROM audit_logs ORDER BY action"))
        return list(rows.scalars())


async def _user(session: AsyncSession) -> User:
    user = User(
        full_name="Owner",
        email="owner@example.com",
        password_hash="not-a-real-hash",
        role=UserRole.OWNER,
    )
    session.add(user)
    await session.flush()
    return user


def test_actions_are_exactly_those_in_adr_0006() -> None:
    assert {action.value for action in AuditAction} == {
        "auth.login_succeeded",
        "auth.login_failed",
        "auth.login_rate_limited",
        "auth.logout",
        "auth.refresh_reuse_detected",
        "auth.owner_bootstrapped",
        "auth.operator_password_reset",
        "user.created",
        "user.updated",
        "user.deactivated",
        "user.reactivated",
        "user.password_reset",
        "category.created",
        "category.updated",
        "product.created",
        "product.updated",
        "product.deactivated",
        "product.reactivated",
    }


# --- Transaction ownership -------------------------------------------------------------------


async def test_record_is_visible_to_others_only_after_the_caller_commits(
    db_session: AsyncSession, data_engine: Engine
) -> None:
    entity_id = uuid.uuid4()

    entry = await record(
        db_session,
        action=AuditAction.PRODUCT_DEACTIVATED,
        entity_type="product",
        entity_id=entity_id,
        old_values={"is_active": True},
        new_values={"is_active": False},
        reason="discontinued by the supplier",
    )

    assert entry.id is not None
    assert db_session.in_transaction()
    assert _committed(data_engine) == []

    await db_session.commit()

    with data_engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM audit_logs")).mappings().one()
    assert row["id"] == entry.id
    assert row["action"] == "product.deactivated"
    assert row["entity_type"] == "product"
    assert row["entity_id"] == entity_id
    assert row["user_id"] is None
    assert row["old_values"] == {"is_active": True}
    assert row["new_values"] == {"is_active": False}
    assert row["reason"] == "discontinued by the supplier"
    assert row["created_at"].utcoffset() is not None


async def test_record_never_manages_the_transaction(
    db_session: AsyncSession, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("record() must leave the transaction to its caller")

    with monkeypatch.context() as patch:
        for method in ("commit", "rollback", "begin", "begin_nested", "close"):
            patch.setattr(db_session, method, forbidden)
        await record(db_session, action=AuditAction.AUTH_LOGOUT, entity_type="user")

    assert db_session.in_transaction()
    assert _committed(data_engine) == []


async def test_rollback_removes_the_audit_row_with_its_parent_operation(
    db_session: AsyncSession, data_engine: Engine
) -> None:
    user = await _user(db_session)
    await record(db_session, action=AuditAction.USER_CREATED, entity_type="user", entity_id=user.id)

    await db_session.rollback()

    assert _committed(data_engine) == []
    with data_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM users")).scalar_one() == 0


async def test_failure_inside_the_callers_transaction_block_discards_the_row(
    db_session: AsyncSession, data_engine: Engine
) -> None:
    with pytest.raises(RuntimeError, match="operation failed"):
        async with db_session.begin():
            await record(db_session, action=AuditAction.AUTH_LOGOUT, entity_type="user")
            raise RuntimeError("operation failed")

    assert _committed(data_engine) == []


async def test_several_records_and_an_actor_in_one_transaction(
    db_session: AsyncSession, data_engine: Engine
) -> None:
    async with db_session.begin():
        user = await _user(db_session)
        for action in (AuditAction.USER_CREATED, AuditAction.USER_UPDATED):
            await record(db_session, action=action, entity_type="user", actor_id=user.id)

    assert _committed(data_engine) == ["user.created", "user.updated"]
    assert _committed(data_engine, "user_id") == [user.id, user.id]


async def test_unknown_actor_fails_immediately(db_session: AsyncSession) -> None:
    with pytest.raises(IntegrityError) as caught:
        await record(
            db_session,
            action=AuditAction.AUTH_LOGOUT,
            entity_type="user",
            actor_id=uuid.uuid4(),
        )

    assert caught.value.orig.diag.constraint_name == "fk_audit_logs_user_id_users"


async def test_database_enforces_the_entity_type_length(db_session: AsyncSession) -> None:
    with pytest.raises(DataError):
        await record(db_session, action=AuditAction.AUTH_LOGOUT, entity_type="x" * 65)


def test_audit_model_works_without_importing_the_auth_models_first() -> None:
    # Regression: the audit model's foreign key needs the "users" table registered. Run in
    # a fresh interpreter, because this test process has already imported everything.
    code = (
        "from app.modules.audit.service import record\n"
        "from app.shared.models import Base\n"
        "from sqlalchemy.orm import configure_mappers\n"
        "configure_mappers()\n"
        "fk = next(iter(Base.metadata.tables['audit_logs'].c.user_id.foreign_keys))\n"
        "assert fk.column.table.name == 'users', fk\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=BACKEND_ROOT, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


# --- Value conversion --------------------------------------------------------------------------


async def test_values_are_converted_without_losing_precision(
    db_session: AsyncSession, data_engine: Engine
) -> None:
    category = uuid.uuid4()
    await record(
        db_session,
        action=AuditAction.PRODUCT_UPDATED,
        entity_type="product",
        old_values={"selling_price": Decimal("45.00"), "reorder_level": Decimal("0.750")},
        new_values={"category_id": category, "unit": QuantityUnit.KG, "description": None},
    )
    await record(
        db_session,
        action=AuditAction.AUTH_LOGIN_SUCCEEDED,
        entity_type="user",
        new_values={"ip_address": ip_address("203.0.113.7")},
    )
    await db_session.commit()

    assert _committed(data_engine, "old_values") == [
        None,
        {"selling_price": "45.00", "reorder_level": "0.750"},
    ]
    assert _committed(data_engine, "new_values") == [
        {"ip_address": "203.0.113.7"},
        {"category_id": str(category), "unit": "KG", "description": None},
    ]


def test_scalar_conversion_of_dates_and_times() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    convert = service._scalar  # no allowlisted key holds a date yet; the conversion is ready

    assert convert(datetime(2026, 12, 22, 0, 1, tzinfo=ist), "v") == "2026-12-22T00:01:00+05:30"
    assert convert(datetime(2026, 12, 21, 18, 31, tzinfo=UTC), "v") == "2026-12-21T18:31:00+00:00"
    assert convert(date(2026, 12, 22), "v") == "2026-12-22"
    assert convert(True, "v") is True
    assert convert(UserRole.OWNER, "v") == "OWNER"
    with pytest.raises(ValueError, match="timezone-aware"):
        convert(datetime(2026, 12, 22, 12, 0), "v")


# --- The fail-closed metadata contract ----------------------------------------------------------


async def _assert_refused(
    session: AsyncSession,
    error: type[Exception],
    values: dict[Any, Any],
    action: AuditAction = AuditAction.USER_UPDATED,
) -> None:
    for field in ("old_values", "new_values"):
        with pytest.raises(error):
            await record(session, action=action, entity_type="user", **{field: values})
    # Refused before the session was touched.
    assert not session.new
    assert not session.in_transaction()


@pytest.mark.parametrize(
    ("action", "values"),
    [
        (AuditAction.AUTH_LOGIN_FAILED, {"details": "password=hunter2-correct-horse"}),
        (AuditAction.AUTH_LOGOUT, {"value": "a-refresh-token-under-a-harmless-key"}),
        (AuditAction.USER_UPDATED, {"description": "anything at all"}),
        (AuditAction.PRODUCT_UPDATED, {"is_active": False}),  # only the transition endpoints
        (AuditAction.AUTH_LOGIN_FAILED, {"email": "victim@example.com"}),  # owner decision Q3
        (AuditAction.AUTH_LOGIN_RATE_LIMITED, {"login": "victim@example.com"}),
        (AuditAction.USER_UPDATED, {"full_name": "New", "note": "unexpected extra field"}),
    ],
    ids=[
        "secret-under-details",
        "token-under-value",
        "description-on-a-user-event",
        "is_active-on-product-update",
        "email-on-failed-login",
        "email-under-another-name",
        "unexpected-field-beside-a-valid-one",
    ],
)
async def test_keys_outside_the_allowlist_are_refused(
    db_session: AsyncSession, action: AuditAction, values: dict[str, Any]
) -> None:
    await _assert_refused(db_session, ValueError, values, action)


@pytest.mark.parametrize(
    "values",
    [
        {"full_name": {"nested": "x"}},
        {"full_name": [{"note": ARGON2_HASH}]},
        {"full_name": ("a", "b")},
        {"full_name": {"a", "b"}},
    ],
    ids=["mapping", "list-hiding-a-hash", "tuple", "set"],
)
async def test_nested_values_are_refused_under_allowed_keys(
    db_session: AsyncSession, values: dict[str, Any]
) -> None:
    await _assert_refused(db_session, TypeError, values)


@pytest.mark.parametrize(
    "values",
    [{"full_name": 1.5}, {"full_name": b"bytes"}, {"full_name": object()}, {1: "a"}],
    ids=["float", "bytes", "object", "non-string-key"],
)
async def test_unsupported_values_are_refused(
    db_session: AsyncSession, values: dict[Any, Any]
) -> None:
    await _assert_refused(db_session, TypeError, values)


@pytest.mark.parametrize(
    ("action", "values"),
    [
        (AuditAction.USER_UPDATED, {"full_name": JWT}),
        (AuditAction.PRODUCT_UPDATED, {"description": f"see Bearer {JWT}"}),
        (AuditAction.USER_UPDATED, {"full_name": ARGON2_HASH}),
    ],
    ids=["jwt", "jwt-inside-text", "argon2-hash"],
)
async def test_credentials_are_refused_even_under_allowed_keys(
    db_session: AsyncSession, action: AuditAction, values: dict[str, Any]
) -> None:
    await _assert_refused(db_session, ValueError, values, action)


async def test_refusal_messages_never_contain_the_value(db_session: AsyncSession) -> None:
    for values in (
        {"details": "hunter2-must-not-leak"},
        {"full_name": f"x {JWT}"},
        {"full_name": [JWT]},
    ):
        with pytest.raises((ValueError, TypeError)) as caught:
            await record(
                db_session, action=AuditAction.USER_UPDATED, entity_type="user", new_values=values
            )
        assert "hunter2" not in str(caught.value)
        assert JWT not in str(caught.value)


async def test_reason_only_where_the_specification_allows_it(db_session: AsyncSession) -> None:
    for action in AuditAction:
        if action in REASON_ACTIONS:
            continue
        with pytest.raises(ValueError, match="does not take a reason"):
            await record(db_session, action=action, entity_type="user", reason="why")

    for bad in ("x" * 501, f"see {JWT}", f"old hash {ARGON2_HASH}"):
        with pytest.raises(ValueError):
            await record(
                db_session,
                action=AuditAction.PRODUCT_DEACTIVATED,
                entity_type="product",
                reason=bad,
            )
    assert not db_session.new

    await record(
        db_session,
        action=AuditAction.PRODUCT_REACTIVATED,
        entity_type="product",
        reason="x" * 500,
    )


def test_every_action_has_an_allowlist_without_secret_keys() -> None:
    assert set(ALLOWED_KEYS) == set(AuditAction)
    for keys in ALLOWED_KEYS.values():
        assert not [key for key in keys if is_secret_key(key)]
    # Owner decision Q3: no login event can carry an email.
    for action in (
        AuditAction.AUTH_LOGIN_SUCCEEDED,
        AuditAction.AUTH_LOGIN_FAILED,
        AuditAction.AUTH_LOGIN_RATE_LIMITED,
        AuditAction.AUTH_REFRESH_REUSE_DETECTED,
        AuditAction.AUTH_LOGOUT,
    ):
        assert not {key for key in ALLOWED_KEYS[action] if "email" in key}


_AUTHENTICATION_EVENTS = [
    AuditAction.AUTH_LOGIN_SUCCEEDED,
    AuditAction.AUTH_LOGIN_FAILED,
    AuditAction.AUTH_LOGIN_RATE_LIMITED,
    AuditAction.AUTH_LOGOUT,
    AuditAction.AUTH_REFRESH_REUSE_DETECTED,
]


@pytest.mark.parametrize("action", _AUTHENTICATION_EVENTS, ids=lambda action: action.value)
async def test_authentication_events_refuse_a_user_agent(
    db_session: AsyncSession, action: AuditAction
) -> None:
    # ADR 0006 "Audit (A11)": the raw User-Agent may contain a password, so the allowlist
    # itself refuses it for every authentication event, not only today's callers.
    assert "user_agent" not in ALLOWED_KEYS[action]
    await _assert_refused(db_session, ValueError, {"user_agent": "Mozilla/5.0"}, action)


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "PASSWORD",
        "new_password",
        "password_hash",
        "passwordConfirm",
        "token",
        "Token_Hash",
        "access_token",
        "refresh_token",
        "jwt",
        "secret",
        "client_SECRET",
        "jwt_secret_key",
        "authorization",
        "cookie",
    ],
)
def test_secret_key_names_are_recognised(key: str) -> None:
    assert is_secret_key(key)


def test_an_allowlist_admitting_a_secret_key_is_refused_at_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patched = dict(ALLOWED_KEYS)
    patched[AuditAction.USER_UPDATED] = frozenset({"full_name", "password_hash"})
    monkeypatch.setattr(service, "ALLOWED_KEYS", patched)

    with pytest.raises(RuntimeError, match="admits secret keys"):
        service._check_allowlists()


# Representative payloads built only from documented fields; every action must accept them.
_SAMPLE_VALUES: dict[str, Any] = {
    "ip_address": ip_address("198.51.100.4"),
    "token_state": "used",
    "via": "cli",
    "sessions_revoked": 2,
    "full_name": "Asha Rao",
    "email": "asha@example.com",
    "role": UserRole.INVENTORY_STAFF,
    "is_active": False,
    "name": "Basmati rice",
    "expiry_warning_days": 2,
    "category_id": uuid.uuid4(),
    "sku": "RICE-1",
    "description": "Long grain",
    "unit": QuantityUnit.KG,
    "selling_price": Decimal("120.50"),
    "cost_price": Decimal("95.00"),
    "reorder_level": Decimal("5.000"),
}


@pytest.mark.parametrize("action", list(AuditAction), ids=lambda action: action.value)
async def test_every_action_accepts_its_documented_fields(
    db_session: AsyncSession, action: AuditAction
) -> None:
    values = {key: _SAMPLE_VALUES[key] for key in ALLOWED_KEYS[action]}

    entry = await record(
        db_session, action=action, entity_type="user", old_values=values, new_values=values
    )

    assert set(entry.new_values) == ALLOWED_KEYS[action]


async def test_an_action_outside_the_list_is_refused(db_session: AsyncSession) -> None:
    with pytest.raises(ValueError):
        await record(db_session, action="user.deleted", entity_type="user")


def test_changed_fields_keeps_only_differences() -> None:
    before = {"name": "Rice", "price": Decimal("45.00"), "unit": "KG", "note": None}
    after = {"name": "Basmati", "price": Decimal("45.00"), "unit": "KG", "sku": "R-1"}

    old, new = changed_fields(before, after)

    assert old == {"name": "Rice", "note": None}
    assert new == {"name": "Basmati", "sku": "R-1"}
    assert changed_fields(before, dict(before)) == ({}, {})
