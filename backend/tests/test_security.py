"""Password hashing, access tokens and refresh tokens (ADR 0006)."""

import asyncio
import base64
import hashlib
import logging
import re
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from argon2 import PasswordHasher

from app.core import security
from app.core.config import Settings

SECRET = "unit-test-signing-key-0123456789abcdef"
PASSWORD = "correct horse battery staple"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        environment="test",
        database_url="postgresql+psycopg://u:p@db:5432/reorderly_test",
        jwt_secret_key=SECRET,
    )


# --- Passwords --------------------------------------------------------------------------


def test_hash_and_verify_round_trip() -> None:
    hashed = security.hash_password_sync(PASSWORD)

    assert hashed.startswith("$argon2id$")
    assert PASSWORD not in hashed
    assert security.verify_password_sync(hashed, PASSWORD) is True
    assert security.verify_password_sync(hashed, PASSWORD + "x") is False
    assert security.password_needs_rehash(hashed) is False


@pytest.mark.parametrize("password", ["x" * 11, "x" * 129, "lone surrogate \ud800 is not unicode"])
def test_hashing_enforces_the_password_policy(password: str) -> None:
    with pytest.raises(security.PasswordPolicyError) as raised:
        security.hash_password_sync(password)

    assert password not in str(raised.value)


@pytest.mark.parametrize("corrupt", ["", "not-a-hash", "$argon2id$v=19$garbage", "é-not-ascii"])
def test_corrupt_stored_hash_is_false_and_logged_without_the_hash(
    corrupt: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=security.__name__):
        assert security.verify_password_sync(corrupt, PASSWORD) is False

    assert [r.levelname for r in caplog.records] == ["WARNING"]
    if corrupt:
        assert corrupt not in caplog.text
    assert PASSWORD not in caplog.text


def test_outdated_parameters_need_a_rehash() -> None:
    old = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1).hash(PASSWORD)

    assert security.verify_password_sync(old, PASSWORD) is True
    assert security.password_needs_rehash(old) is True


@pytest.mark.parametrize("password", ["a" * 12, "a" * 128, "é" * 12, "🔑" * 128, " " * 12])
def test_password_policy_accepts_the_length_range(password: str) -> None:
    security.check_password_policy(password)


@pytest.mark.parametrize("password", ["", "a" * 11, "a" * 129, "a" * 11 + "\ud800"])
def test_password_policy_rejects_without_echoing(password: str) -> None:
    with pytest.raises(security.PasswordPolicyError) as caught:
        security.check_password_policy(password)

    if password:
        assert password not in str(caught.value)


def test_unencodable_password_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    hashed = security.hash_password_sync(PASSWORD)

    assert security.verify_password_sync(hashed, "\ud800" * 12) is False
    security.verify_dummy_password_sync("\ud800" * 12)
    assert caplog.records == []


async def test_dummy_verification_uses_one_argon2id_hash() -> None:
    assert await security.verify_dummy_password(PASSWORD) is None
    first = security._dummy_hash
    security.verify_dummy_password_sync("anything else")

    assert first is not None
    assert first.startswith("$argon2id$")
    assert security._dummy_hash == first
    assert security.password_needs_rehash(first) is False  # same cost as a real hash


async def test_async_wrappers_run_in_a_worker_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    hashed = await security.hash_password(PASSWORD)
    assert await security.verify_password(hashed, PASSWORD) is True
    assert await security.verify_password(hashed, "wrong password here") is False

    threads: list[int] = []
    monkeypatch.setattr(
        security, "hash_password_sync", lambda _: threads.append(threading.get_ident()) or "h"
    )
    await security.hash_password(PASSWORD)

    assert threads[0] != threading.get_ident()


async def test_concurrent_hashing_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    lock = threading.Lock()
    running: list[int] = [0, 0]  # current, peak

    class SlowHasher:
        def hash(self, _: str) -> str:
            with lock:
                running[0] += 1
                running[1] = max(running)
            time.sleep(0.05)
            with lock:
                running[0] -= 1
            return "h"

    monkeypatch.setattr(security, "_hasher", SlowHasher())

    await asyncio.gather(*(security.hash_password(PASSWORD) for _ in range(12)))

    assert 1 < running[1] <= security.MAX_CONCURRENT_HASHES


# --- Access tokens ------------------------------------------------------------------------


def _claims(**changes: Any) -> dict[str, Any]:
    now = int(datetime.now(UTC).timestamp())
    claims: dict[str, Any] = {
        "sub": str(uuid.uuid4()),
        "role": "OWNER",
        "type": "access",
        "iat": now,
        "exp": now + 60,
        "jti": "abc",
        "iss": "reorderly",
        "aud": "reorderly-api",
    }
    claims.update(changes)
    return claims


def _encode(claims: dict[str, Any], key: str | None = SECRET, algorithm: str = "HS256") -> str:
    return jwt.encode(claims, key, algorithm=algorithm)


def _assert_invalid(token: str, settings: Settings) -> None:
    with pytest.raises(security.InvalidAccessTokenError) as caught:
        security.decode_access_token(token, settings)
    if len(token) > 20:  # shorter probes occur in ordinary words
        assert token not in str(caught.value)
    assert caught.value.__suppress_context__ or caught.value.__context__ is None


def test_access_token_round_trip(settings: Settings) -> None:
    user_id = uuid.uuid4()
    issued = security.create_access_token(user_id=user_id, role="OWNER", settings=settings)

    claims = security.decode_access_token(issued.token, settings)

    assert claims.user_id == user_id
    assert claims.role == "OWNER"
    assert claims.expires_at == issued.expires_at
    assert claims.expires_at - claims.issued_at == timedelta(seconds=900)
    assert issued.expires_in == 900
    assert issued.token not in repr(issued)
    raw = jwt.decode(issued.token, options={"verify_signature": False})
    assert set(raw) == {"sub", "role", "type", "iat", "exp", "jti", "iss", "aud"}
    assert (raw["sub"], raw["type"]) == (str(user_id), "access")
    assert (raw["iss"], raw["aud"]) == ("reorderly", "reorderly-api")
    assert jwt.get_unverified_header(issued.token)["alg"] == "HS256"


def test_each_token_has_its_own_id(settings: Settings) -> None:
    user_id = uuid.uuid4()
    ids = {
        security.decode_access_token(
            security.create_access_token(user_id=user_id, role="OWNER", settings=settings).token,
            settings,
        ).jti
        for _ in range(5)
    }

    assert len(ids) == 5


def test_expired_token(settings: Settings) -> None:
    issued = security.create_access_token(
        user_id=uuid.uuid4(),
        role="OWNER",
        settings=settings,
        now=datetime.now(UTC) - timedelta(seconds=901),
    )

    with pytest.raises(security.AccessTokenExpiredError):
        security.decode_access_token(issued.token, settings)


def test_naive_issue_time_is_rejected(settings: Settings) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        security.create_access_token(
            user_id=uuid.uuid4(), role="OWNER", settings=settings, now=datetime(2026, 1, 1)
        )


def test_tampered_payload_and_signature(settings: Settings) -> None:
    header, _, signature = _encode(_claims(role="INVENTORY_STAFF")).split(".")
    other_payload = _encode(_claims()).split(".")[1]
    _assert_invalid(f"{header}.{other_payload}.{signature}", settings)
    flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
    _assert_invalid(f"{header}.{other_payload}.{flipped}", settings)


@pytest.mark.parametrize(
    "changes",
    [
        {"iss": "someone-else"},
        {"aud": "another-api"},
        {"aud": ["reorderly-api", "another-api"]},
        {"type": "refresh"},
        {"sub": "not-a-uuid"},
        {"sub": 42},
        {"sub": ""},
        {"role": 1},
        {"role": ""},
        {"jti": 5},
        {"iat": "yesterday"},
        {"iat": 9_999_999_999, "exp": 10_000_000_999},
        {"exp": 10**30},
    ],
    ids=str,
)
def test_wrong_claims_are_invalid(settings: Settings, changes: dict[str, Any]) -> None:
    _assert_invalid(_encode(_claims(**changes)), settings)


@pytest.mark.parametrize("claim", ["sub", "role", "type", "iat", "exp", "jti", "iss", "aud"])
def test_missing_claim_is_invalid(settings: Settings, claim: str) -> None:
    claims = _claims()
    del claims[claim]

    _assert_invalid(_encode(claims), settings)


def test_wrong_key_and_algorithms_are_invalid(settings: Settings) -> None:
    _assert_invalid(_encode(_claims(), key="another-signing-key-0123456789abcdef"), settings)
    _assert_invalid(_encode(_claims(), key=None, algorithm="none"), settings)
    _assert_invalid(_encode(_claims(), key=SECRET * 2, algorithm="HS512"), settings)


def test_malformed_tokens_are_invalid(settings: Settings) -> None:
    nested = base64.urlsafe_b64encode(b"[" * 100_000).decode().rstrip("=")
    for token in ["", "a", "a.b.c", "....", "\ud800.a.b", f"{nested}.e30.c2ln"]:
        _assert_invalid(token, settings)


# --- Refresh tokens -----------------------------------------------------------------------


def test_refresh_token_format_and_uniqueness() -> None:
    tokens = {security.generate_refresh_token() for _ in range(100)}

    assert len(tokens) == 100
    for token in tokens:
        assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)  # 32 random bytes


def test_refresh_token_hash_is_sha256_hex() -> None:
    digest = security.hash_refresh_token("abc")

    assert digest == hashlib.sha256(b"abc").hexdigest()
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
