"""Helpers for the authentication tests (users, requests, audit rows, lock observation)."""

import asyncio
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from argon2 import PasswordHasher
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import Connection, Engine, text

from app.core.security import hash_password_sync
from app.modules.auth.models import UserRole

PASSWORD = "correct horse battery staple"
WRONG_PASSWORD = "incorrect horse battery staple"
CLIENT_IP = "127.0.0.1"  # the peer address the test transports report

# Weaker parameters than the library defaults, so the stored hash "needs a rehash".
OUTDATED_HASHER = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1)


def create_user(
    engine: Engine,
    *,
    email: str = "owner@example.com",
    password: str = PASSWORD,
    role: UserRole = UserRole.OWNER,
    is_active: bool = True,
    password_hash: str | None = None,
    full_name: str = "Store Owner",
) -> uuid.UUID:
    with engine.begin() as conn:
        return conn.execute(
            text(
                "INSERT INTO users (full_name, email, password_hash, role, is_active) "
                "VALUES (:name, :email, :hash, :role, :active) RETURNING id"
            ),
            {
                "name": full_name,
                "email": email,
                "hash": password_hash or hash_password_sync(password),
                "role": role.value,
                "active": is_active,
            },
        ).scalar_one()


def client_for(app: FastAPI, ip: str = CLIENT_IP) -> AsyncClient:
    transport = ASGITransport(app=app, raise_app_exceptions=False, client=(ip, 50000))
    return AsyncClient(transport=transport, base_url="http://testserver")


async def login(
    client: AsyncClient,
    email: str = "owner@example.com",
    password: str = PASSWORD,
    headers: dict[str, str] | None = None,
) -> Response:
    return await client.post(
        "/api/v1/auth/login", json={"email": email, "password": password}, headers=headers
    )


def audit_rows(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT action, entity_type, entity_id, user_id, old_values, new_values, reason "
                "FROM audit_logs ORDER BY created_at, action"
            )
        )
        return [dict(row) for row in rows.mappings()]


def attempt_rows(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT email, host(ip_address) AS ip, attempted_at, failed_at "
                "FROM login_attempts ORDER BY attempted_at"
            )
        )
        return [dict(row) for row in rows.mappings()]


def add_attempts(
    engine: Engine,
    count: int,
    *,
    email: str = "owner@example.com",
    ip: str = CLIENT_IP,
    failed: bool = True,
    age_seconds: int = 0,
) -> None:
    with engine.begin() as conn:
        for _ in range(count):
            conn.execute(
                text(
                    "INSERT INTO login_attempts (email, ip_address, attempted_at, failed_at) "
                    "VALUES (:email, CAST(:ip AS inet), now() - make_interval(secs => :age), "
                    "CASE WHEN :failed THEN now() - make_interval(secs => :age) END)"
                ),
                {"email": email, "ip": ip, "age": age_seconds, "failed": failed},
            )


def password_hash_of(engine: Engine, user_id: uuid.UUID) -> str:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT password_hash FROM users WHERE id = :id"), {"id": user_id}
        ).scalar_one()


def _lock_waiters(engine: Engine, query_fragment: str) -> int:
    with engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock' "
                "AND query ILIKE :fragment"
            ),
            {"fragment": f"%{query_fragment}%"},
        ).scalar_one()


async def wait_for_lock_waiters(
    engine: Engine, count: int, query_fragment: str, within_seconds: float = 20.0
) -> None:
    """Wait until ``count`` backends are blocked on a lock in a query containing the text.

    This observes PostgreSQL itself (``pg_stat_activity``), so the test knows the requests
    have reached the lock instead of guessing with a sleep. Runs off the event loop.
    """
    deadline = time.monotonic() + within_seconds
    while True:
        waiting = await asyncio.to_thread(_lock_waiters, engine, query_fragment)
        if waiting >= count:
            return
        if time.monotonic() > deadline:
            raise AssertionError(f"only {waiting} of {count} requests reached the lock")
        await asyncio.sleep(0.02)


@contextmanager
def holding_user_row(engine: Engine, user_id: uuid.UUID) -> Iterator[Connection]:
    """An open transaction holding the user's row lock (as a concurrent change would)."""
    conn = engine.connect()
    try:
        transaction = conn.begin()
        conn.execute(text("SELECT 1 FROM users WHERE id = :id FOR NO KEY UPDATE"), {"id": user_id})
        yield conn
        if transaction.is_active:
            transaction.rollback()
    finally:
        conn.close()


@contextmanager
def holding_attempt_lock(
    engine: Engine, email: str = "owner@example.com", ip: str = CLIENT_IP
) -> Iterator[Connection]:
    """Hold the login-attempt advisory lock for this email and IP (session level)."""
    conn = engine.connect()
    params = {"email": email, "ip": ip}
    try:
        conn.execute(text("SELECT pg_advisory_lock(2, hashtext(:email || '|' || :ip))"), params)
        conn.commit()
        yield conn
    finally:
        conn.execute(text("SELECT pg_advisory_unlock_all()"))
        conn.commit()
        conn.close()


def release_attempt_lock(conn: Connection) -> None:
    conn.execute(text("SELECT pg_advisory_unlock_all()"))
    conn.commit()
