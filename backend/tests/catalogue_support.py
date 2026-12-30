"""Helpers for the catalogue tests: users and tokens, categories and products, owner lock.

Users are created with a placeholder password hash and signed in by issuing an access token
directly, so no test pays for Argon2 unless it tests passwords. The placeholder cannot sign in
through ``/auth/login``: it is not an Argon2 hash.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Connection, Engine, text

from app.core.config import Settings
from app.core.locks import OWNER_LOCK_CLASS, OWNER_LOCK_KEY
from app.core.security import create_access_token
from app.modules.auth.models import UserRole

PLACEHOLDER_PASSWORD_HASH = "not-an-argon2-hash"


# --- Users and tokens ------------------------------------------------------------------------


def create_actor(
    engine: Engine,
    *,
    role: UserRole = UserRole.OWNER,
    is_active: bool = True,
    email: str | None = None,
    full_name: str = "Test User",
) -> uuid.UUID:
    """A user who is only ever signed in with ``token_for`` (no Argon2 work)."""
    email = email or f"{role.value.lower()}-{uuid.uuid4().hex[:8]}@example.com"
    with engine.begin() as conn:
        return conn.execute(
            text(
                "INSERT INTO users (full_name, email, password_hash, role, is_active) "
                "VALUES (:name, :email, :hash, :role, :active) RETURNING id"
            ),
            {
                "name": full_name,
                "email": email,
                "hash": PLACEHOLDER_PASSWORD_HASH,
                "role": role.value,
                "active": is_active,
            },
        ).scalar_one()


def set_user(
    conn: Connection,
    user_id: uuid.UUID,
    *,
    role: UserRole | None = None,
    is_active: bool | None = None,
) -> None:
    """Change a user's role or status on an open connection (for example one holding the
    owner lock, as a real demotion or deactivation does)."""
    changes: dict[str, Any] = {}
    if role is not None:
        changes["role"] = role.value
    if is_active is not None:
        changes["is_active"] = is_active
    assert changes, "nothing to change"
    assignments = ", ".join(f"{column} = :{column}" for column in changes)
    conn.execute(text(f"UPDATE users SET {assignments} WHERE id = :id"), {**changes, "id": user_id})


def token_for(user_id: uuid.UUID, role: UserRole, settings: Settings) -> str:
    """A valid access token for an existing user, issued without signing in."""
    return create_access_token(user_id=user_id, role=role.value, settings=settings).token


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- Categories and products -----------------------------------------------------------------

# The six categories migration 0003 seeds, with their SRS FR-07 expiry warning windows (days).
SRS_DEFAULT_WINDOWS = {
    "Dairy": 2,
    "Bakery": 1,
    "Fruits and vegetables": 2,
    "Packaged food": 7,
    "Frozen food": 14,
    "Other": 7,
}


def category_id(engine: Engine, name: str = "Dairy") -> uuid.UUID:
    """The id of a category, for example one of the six migration 0003 seeds."""
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT id FROM product_categories WHERE name = :name"), {"name": name}
        ).scalar_one()


def create_category(engine: Engine, name: str, expiry_warning_days: int = 7) -> uuid.UUID:
    with engine.begin() as conn:
        return conn.execute(
            text(
                "INSERT INTO product_categories (name, expiry_warning_days) "
                "VALUES (:name, :days) RETURNING id"
            ),
            {"name": name, "days": expiry_warning_days},
        ).scalar_one()


def create_product(engine: Engine, **overrides: Any) -> uuid.UUID:
    """A valid product, inserted directly. Numbers are strings, cast by PostgreSQL.

    Every override is inserted as given, ``None`` included, so PostgreSQL itself rejects
    invalid values. Only an *omitted* ``category_id`` gets the seeded Dairy category; an
    explicit ``category_id=None`` is inserted as NULL and fails the NOT NULL constraint.
    """
    values: dict[str, Any] = {
        "category_id": None,  # replaced below unless the caller supplied one
        "sku": "MILK-1L",
        "name": "Milk 1 L",
        "description": None,
        "unit": "PIECE",
        "selling_price": "60.00",
        "cost_price": "50.00",
        "reorder_level": "0",
        "is_active": True,
    }
    unknown = set(overrides) - set(values)
    assert not unknown, f"unknown product fields: {sorted(unknown)}"
    if "category_id" not in overrides:
        values["category_id"] = category_id(engine)
    values |= overrides
    with engine.begin() as conn:
        return conn.execute(
            text(
                "INSERT INTO products (category_id, sku, name, description, unit, "
                "selling_price, cost_price, reorder_level, is_active) VALUES (:category_id, "
                ":sku, :name, :description, :unit, CAST(:selling_price AS numeric), "
                "CAST(:cost_price AS numeric), CAST(:reorder_level AS numeric), :is_active) "
                "RETURNING id"
            ),
            values,
        ).scalar_one()


# --- The owner lock ----------------------------------------------------------------------------

_OWNER_LOCK = {"lock_class": OWNER_LOCK_CLASS, "lock_key": OWNER_LOCK_KEY}


@contextmanager
def holding_owner_lock(engine: Engine, *, exclusive: bool) -> Iterator[Connection]:
    """An open transaction holding the owner lock, as a concurrent owner-only change would.

    Commit the yielded connection to release the lock with its changes (for example a
    demotion made under the exclusive lock); otherwise it is rolled back on exit.
    """
    function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    conn = engine.connect()
    try:
        transaction = conn.begin()
        conn.execute(text(f"SELECT {function}(:lock_class, :lock_key)"), _OWNER_LOCK)
        yield conn
        if transaction.is_active:
            transaction.rollback()
    finally:
        conn.close()


def owner_lock_holders(engine: Engine) -> list[tuple[int, str]]:
    """``(pid, mode)`` of every granted owner lock in this engine's database, from any
    session. Advisory locks are per database, but pg_locks shows the whole server."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT pid, mode FROM pg_locks WHERE locktype = 'advisory' AND granted "
                "AND database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
                "AND classid = :lock_class AND objid = :lock_key AND objsubid = 2 "
                "ORDER BY pid, mode"
            ),
            _OWNER_LOCK,
        )
        return [(pid, mode) for pid, mode in rows]


def owner_lock_is_free(engine: Engine) -> bool:
    """Whether the owner lock can be taken exclusively right now (released at once)."""
    with engine.begin() as conn:
        return conn.execute(
            text("SELECT pg_try_advisory_xact_lock(:lock_class, :lock_key)"), _OWNER_LOCK
        ).scalar_one()
