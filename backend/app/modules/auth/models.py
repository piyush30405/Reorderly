"""Users, login sessions and login attempts (docs/adr/0006; Phase 2 specification 3.1).

The schema is created by migration ``0002``; these models must mirror its DDL. There are
deliberately no ORM relationships, so nothing can lazy-load in async code.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from ipaddress import IPv4Address, IPv6Address

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ENUM, INET, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.models import Base, CreatedAtMixin, TimestampMixin, UUIDPrimaryKeyMixin


class UserRole(StrEnum):
    OWNER = "OWNER"
    INVENTORY_STAFF = "INVENTORY_STAFF"


# create_type=False: only the migration creates and drops the PostgreSQL type.
user_role_type = ENUM(
    UserRole,
    name="user_role",
    create_type=False,
    values_callable=lambda roles: [role.value for role in roles],
)


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("length(btrim(full_name)) > 0", name="full_name_not_blank"),
        CheckConstraint("email = lower(btrim(email))", name="email_normalised"),
        UniqueConstraint("email"),
    )

    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[UserRole] = mapped_column(user_role_type, nullable=False)
    is_active: Mapped[bool] = mapped_column(nullable=False, server_default=text("true"))


class RefreshTokenFamily(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """One row per login session."""

    __tablename__ = "refresh_token_families"
    __table_args__ = (
        CheckConstraint(
            "revoked_reason IN ('logout','replay_detected','user_inactive','password_reset')",
            name="revoked_reason_valid",
        ),
        CheckConstraint("(revoked_at IS NULL) = (revoked_reason IS NULL)", name="revocation"),
        Index("ix_refresh_token_families_user_id", "user_id"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_reason: Mapped[str | None] = mapped_column(String(32))


class RefreshToken(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """A single-use refresh token. Only its SHA-256 digest is stored."""

    __tablename__ = "refresh_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash"),
        Index("ix_refresh_tokens_family_id", "family_id"),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("refresh_token_families.id", ondelete="RESTRICT"),
        nullable=False,
    )
    token_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LoginAttempt(UUIDPrimaryKeyMixin, Base):
    """A failed or in-progress login attempt, for rate limiting."""

    __tablename__ = "login_attempts"
    __table_args__ = (
        Index("ix_login_attempts_email_ip_time", "email", "ip_address", "attempted_at"),
    )

    email: Mapped[str] = mapped_column(String(254), nullable=False)
    ip_address: Mapped[IPv4Address | IPv6Address] = mapped_column(INET, nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
