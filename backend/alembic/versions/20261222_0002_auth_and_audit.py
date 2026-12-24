"""Authentication and audit tables.

Creates the ``user_role`` type and the tables ``users``, ``refresh_token_families``,
``refresh_tokens``, ``login_attempts`` and ``audit_logs`` (Phase 2 specification 3.1).

``refresh_token_families``, ``refresh_tokens`` and ``login_attempts`` are not in the SRS
entity list. They are needed for per-session locking, refresh-token rotation and replay
detection, and login rate limiting without Redis (ADR 0006 B; specification 3.4).

``audit_logs.entity_id`` is nullable: a failed login with an unknown email has no entity.

Every constraint is named explicitly, following app/shared/models.py.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE TYPE user_role AS ENUM ('OWNER', 'INVENTORY_STAFF')")
    op.execute(
        """
        CREATE TABLE users (
            id            uuid         NOT NULL DEFAULT gen_random_uuid(),
            full_name     varchar(120) NOT NULL,
            email         varchar(254) NOT NULL,
            password_hash text         NOT NULL,
            role          user_role    NOT NULL,
            is_active     boolean      NOT NULL DEFAULT true,
            created_at    timestamptz  NOT NULL DEFAULT now(),
            updated_at    timestamptz  NOT NULL DEFAULT now(),
            CONSTRAINT pk_users PRIMARY KEY (id),
            CONSTRAINT uq_users_email UNIQUE (email),
            CONSTRAINT ck_users_full_name_not_blank CHECK (length(btrim(full_name)) > 0),
            CONSTRAINT ck_users_email_normalised CHECK (email = lower(btrim(email)))
        )
        """
    )
    op.execute(
        """
        CREATE TABLE refresh_token_families (
            id             uuid        NOT NULL DEFAULT gen_random_uuid(),
            user_id        uuid        NOT NULL,
            expires_at     timestamptz NOT NULL,
            revoked_at     timestamptz NULL,
            revoked_reason varchar(32) NULL,
            created_at     timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT pk_refresh_token_families PRIMARY KEY (id),
            CONSTRAINT fk_refresh_token_families_user_id_users
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE RESTRICT,
            CONSTRAINT ck_refresh_token_families_revoked_reason_valid
                CHECK (revoked_reason IN
                       ('logout', 'replay_detected', 'user_inactive', 'password_reset')),
            CONSTRAINT ck_refresh_token_families_revocation
                CHECK ((revoked_at IS NULL) = (revoked_reason IS NULL))
        )
        """
    )
    op.execute(
        """
        CREATE TABLE refresh_tokens (
            id         uuid        NOT NULL DEFAULT gen_random_uuid(),
            family_id  uuid        NOT NULL,
            token_hash char(64)    NOT NULL,
            used_at    timestamptz NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT pk_refresh_tokens PRIMARY KEY (id),
            CONSTRAINT fk_refresh_tokens_family_id_refresh_token_families
                FOREIGN KEY (family_id) REFERENCES refresh_token_families (id)
                ON DELETE RESTRICT,
            CONSTRAINT uq_refresh_tokens_token_hash UNIQUE (token_hash)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE login_attempts (
            id           uuid         NOT NULL DEFAULT gen_random_uuid(),
            email        varchar(254) NOT NULL,
            ip_address   inet         NOT NULL,
            attempted_at timestamptz  NOT NULL DEFAULT now(),
            failed_at    timestamptz  NULL,
            CONSTRAINT pk_login_attempts PRIMARY KEY (id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE audit_logs (
            id          uuid        NOT NULL DEFAULT gen_random_uuid(),
            user_id     uuid        NULL,
            action      varchar(64) NOT NULL,
            entity_type varchar(64) NOT NULL,
            entity_id   uuid        NULL,
            old_values  jsonb       NULL,
            new_values  jsonb       NULL,
            reason      text        NULL,
            created_at  timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT pk_audit_logs PRIMARY KEY (id),
            CONSTRAINT fk_audit_logs_user_id_users
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE RESTRICT
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_refresh_token_families_user_id ON refresh_token_families (user_id)"
    )
    op.execute("CREATE INDEX ix_refresh_tokens_family_id ON refresh_tokens (family_id)")
    op.execute(
        "CREATE INDEX ix_login_attempts_email_ip_time "
        "ON login_attempts (email, ip_address, attempted_at)"
    )
    op.execute("CREATE INDEX ix_audit_logs_entity ON audit_logs (entity_type, entity_id)")
    op.execute("CREATE INDEX ix_audit_logs_user_time ON audit_logs (user_id, created_at)")
    op.execute("CREATE INDEX ix_audit_logs_created_at ON audit_logs (created_at)")


def downgrade() -> None:
    # Indexes and constraints go with their tables.
    op.execute("DROP TABLE audit_logs")
    op.execute("DROP TABLE login_attempts")
    op.execute("DROP TABLE refresh_tokens")
    op.execute("DROP TABLE refresh_token_families")
    op.execute("DROP TABLE users")
    op.execute("DROP TYPE user_role")
