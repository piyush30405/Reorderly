"""Model round trips and database constraints, on the data-test database."""

import uuid
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from typing import Any

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditLog
from app.modules.auth.models import (
    LoginAttempt,
    RefreshToken,
    RefreshTokenFamily,
    User,
    UserRole,
)

TOKEN_HASH = "a" * 64


def _user(**overrides: Any) -> User:
    values: dict[str, Any] = {
        "full_name": "Asha Rao",
        "email": "asha@example.com",
        "password_hash": "not-a-real-hash",
        "role": UserRole.OWNER,
    }
    return User(**(values | overrides))


def _family(user_id: uuid.UUID, **overrides: Any) -> RefreshTokenFamily:
    values: dict[str, Any] = {
        "user_id": user_id,
        "expires_at": datetime.now(UTC) + timedelta(days=7),
    }
    return RefreshTokenFamily(**(values | overrides))


async def _save(session: AsyncSession, row: Any) -> Any:
    session.add(row)
    await session.commit()
    return row


async def _violated_constraint(session: AsyncSession, row: Any) -> str:
    session.add(row)
    with pytest.raises(IntegrityError) as caught:
        await session.flush()
    await session.rollback()
    return caught.value.orig.diag.constraint_name


async def _reload(session: AsyncSession, model: type, row_id: uuid.UUID) -> Any:
    return await session.scalar(
        select(model).where(model.id == row_id).execution_options(populate_existing=True)
    )


async def test_user_round_trip_and_defaults(db_session: AsyncSession) -> None:
    saved = await _save(db_session, _user(role=UserRole.INVENTORY_STAFF))

    user = await _reload(db_session, User, saved.id)

    assert isinstance(user.id, uuid.UUID)
    assert user.role is UserRole.INVENTORY_STAFF
    assert user.is_active is True
    assert user.created_at.utcoffset() is not None
    assert user.updated_at == user.created_at


async def test_updating_a_user_moves_updated_at(db_session: AsyncSession) -> None:
    user = await _save(db_session, _user())
    created = (await _reload(db_session, User, user.id)).updated_at

    user.full_name = "Asha R."
    await db_session.commit()

    assert (await _reload(db_session, User, user.id)).updated_at > created


async def test_session_token_and_attempt_round_trip(db_session: AsyncSession) -> None:
    user = await _save(db_session, _user())
    family = await _save(db_session, _family(user.id))
    token = await _save(db_session, RefreshToken(family_id=family.id, token_hash=TOKEN_HASH))
    attempt = await _save(
        db_session, LoginAttempt(email="asha@example.com", ip_address=ip_address("203.0.113.7"))
    )
    ipv6 = await _save(
        db_session, LoginAttempt(email="asha@example.com", ip_address=ip_address("2001:db8::1"))
    )

    family = await _reload(db_session, RefreshTokenFamily, family.id)
    token = await _reload(db_session, RefreshToken, token.id)
    attempt = await _reload(db_session, LoginAttempt, attempt.id)
    ipv6 = await _reload(db_session, LoginAttempt, ipv6.id)

    assert family.revoked_at is None and family.revoked_reason is None
    assert family.created_at.utcoffset() is not None
    assert token.token_hash == TOKEN_HASH
    assert token.used_at is None
    assert attempt.ip_address == ip_address("203.0.113.7")
    assert ipv6.ip_address == ip_address("2001:db8::1")
    assert attempt.attempted_at.utcoffset() is not None
    assert attempt.failed_at is None


async def test_audit_log_jsonb_round_trip(db_session: AsyncSession) -> None:
    values = {"name": "Rice", "nested": {"list": [1, "2", None, True]}}
    saved = await _save(db_session, AuditLog(action="x", entity_type="product", new_values=values))

    entry = await _reload(db_session, AuditLog, saved.id)

    assert entry.new_values == values
    assert entry.old_values is None
    stored_null = await db_session.scalar(text("SELECT old_values IS NULL FROM audit_logs"))
    assert stored_null is True


@pytest.mark.parametrize("reason", ["logout", "replay_detected", "user_inactive", "password_reset"])
async def test_each_revocation_reason_is_accepted(db_session: AsyncSession, reason: str) -> None:
    user = await _save(db_session, _user())

    await _save(db_session, _family(user.id, revoked_at=datetime.now(UTC), revoked_reason=reason))


async def test_email_is_unique(db_session: AsyncSession) -> None:
    await _save(db_session, _user())

    assert await _violated_constraint(db_session, _user()) == "uq_users_email"


@pytest.mark.parametrize("email", ["Asha@example.com", " asha@example.com", "asha@example.com "])
async def test_email_must_be_normalised(db_session: AsyncSession, email: str) -> None:
    name = await _violated_constraint(db_session, _user(email=email))

    assert name == "ck_users_email_normalised"


@pytest.mark.parametrize("full_name", ["", "   "])
async def test_full_name_must_not_be_blank(db_session: AsyncSession, full_name: str) -> None:
    name = await _violated_constraint(db_session, _user(full_name=full_name))

    assert name == "ck_users_full_name_not_blank"


async def test_unknown_role_is_rejected(db_session: AsyncSession) -> None:
    # Enum violations carry no constraint name; the error names the type instead.
    with pytest.raises(DataError, match="invalid input value for enum user_role"):
        await db_session.execute(
            text(
                "INSERT INTO users (full_name, email, password_hash, role) "
                "VALUES ('A', 'a@example.com', 'h', 'ADMIN')"
            )
        )


async def test_revocation_reason_must_be_known(db_session: AsyncSession) -> None:
    user = await _save(db_session, _user())
    family = _family(user.id, revoked_at=datetime.now(UTC), revoked_reason="because")

    name = await _violated_constraint(db_session, family)

    assert name == "ck_refresh_token_families_revoked_reason_valid"


@pytest.mark.parametrize(
    "fields",
    [{"revoked_at": datetime.now(UTC)}, {"revoked_reason": "logout"}],
    ids=["time without reason", "reason without time"],
)
async def test_revocation_time_and_reason_go_together(
    db_session: AsyncSession, fields: dict[str, Any]
) -> None:
    user = await _save(db_session, _user())

    name = await _violated_constraint(db_session, _family(user.id, **fields))

    assert name == "ck_refresh_token_families_revocation"


async def test_token_hash_is_unique(db_session: AsyncSession) -> None:
    user = await _save(db_session, _user())
    family = await _save(db_session, _family(user.id))
    family_id = family.id
    await _save(db_session, RefreshToken(family_id=family_id, token_hash=TOKEN_HASH))

    name = await _violated_constraint(
        db_session, RefreshToken(family_id=family_id, token_hash=TOKEN_HASH)
    )

    assert name == "uq_refresh_tokens_token_hash"


@pytest.mark.parametrize(
    ("row", "constraint"),
    [
        (lambda: _family(uuid.uuid4()), "fk_refresh_token_families_user_id_users"),
        (
            lambda: RefreshToken(family_id=uuid.uuid4(), token_hash=TOKEN_HASH),
            "fk_refresh_tokens_family_id_refresh_token_families",
        ),
        (
            lambda: AuditLog(action="x", entity_type="user", user_id=uuid.uuid4()),
            "fk_audit_logs_user_id_users",
        ),
    ],
    ids=["family without user", "token without family", "audit without actor"],
)
async def test_missing_parent_is_rejected(
    db_session: AsyncSession, row: Any, constraint: str
) -> None:
    assert await _violated_constraint(db_session, row()) == constraint


@pytest.mark.parametrize(
    ("child", "constraint"),
    [
        (_family, "fk_refresh_token_families_user_id_users"),
        (
            lambda user_id: AuditLog(action="x", entity_type="user", user_id=user_id),
            "fk_audit_logs_user_id_users",
        ),
    ],
    ids=["session", "audit row"],
)
async def test_referenced_user_cannot_be_deleted(
    db_session: AsyncSession, child: Any, constraint: str
) -> None:
    user_id = (await _save(db_session, _user())).id
    await _save(db_session, child(user_id))

    with pytest.raises(IntegrityError) as caught:
        await db_session.execute(delete(User).where(User.id == user_id))

    assert caught.value.orig.diag.constraint_name == constraint


async def test_referenced_session_cannot_be_deleted(db_session: AsyncSession) -> None:
    user = await _save(db_session, _user())
    family_id = (await _save(db_session, _family(user.id))).id
    await _save(db_session, RefreshToken(family_id=family_id, token_hash=TOKEN_HASH))

    with pytest.raises(IntegrityError) as caught:
        await db_session.execute(
            delete(RefreshTokenFamily).where(RefreshTokenFamily.id == family_id)
        )

    name = caught.value.orig.diag.constraint_name
    assert name == "fk_refresh_tokens_family_id_refresh_token_families"
