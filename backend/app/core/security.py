"""Password hashing and token primitives (docs/adr/0006).

No database access and no HTTP concerns. Nothing here may put a password, password hash,
token or signing key into a log message or exception message.
"""

import contextlib
import hashlib
import logging
import secrets
import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

import anyio.to_thread
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import Settings

logger = logging.getLogger(__name__)

# --- Passwords ------------------------------------------------------------------------------

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128

# Each Argon2id operation uses about 64 MiB, so cap how many run at once. A threading
# primitive, because asyncio/anyio primitives are bound to one event loop.
MAX_CONCURRENT_HASHES = 4
_hash_slots = threading.BoundedSemaphore(MAX_CONCURRENT_HASHES)

_hasher = PasswordHasher()  # Argon2id with the library's RFC 9106 defaults

_dummy_hash: str | None = None
_dummy_hash_lock = threading.Lock()


class PasswordPolicyError(ValueError):
    """The password does not meet the policy. The message never contains the password."""


def _password_bytes(password: str) -> bytes:
    # A JSON body can carry lone surrogates, which strict UTF-8 refuses to encode. No
    # stored hash can match them (the policy rejects them), so encode rather than raise.
    return password.encode("utf-8", "surrogatepass")


def check_password_policy(password: str) -> None:
    """Length only, counted in characters; no composition rules (NIST SP 800-63B)."""
    if len(password) < PASSWORD_MIN_LENGTH:
        raise PasswordPolicyError(f"Password must be at least {PASSWORD_MIN_LENGTH} characters")
    if len(password) > PASSWORD_MAX_LENGTH:
        raise PasswordPolicyError(f"Password must be at most {PASSWORD_MAX_LENGTH} characters")
    if any("\ud800" <= char <= "\udfff" for char in password):
        raise PasswordPolicyError("Password contains characters that are not valid Unicode")


def hash_password_sync(password: str) -> str:
    """Hash a new password. Enforces the policy, so no code path can store one that breaks it.

    Raises ``PasswordPolicyError`` (before any hashing work) if the password is not allowed.
    """
    check_password_policy(password)
    with _hash_slots:
        return _hasher.hash(password)


def verify_password_sync(password_hash: str, password: str) -> bool:
    with _hash_slots:
        try:
            return _hasher.verify(password_hash, _password_bytes(password))
        except VerifyMismatchError:
            return False
        # ValueError covers a corrupt hash that is not even ASCII.
        except (VerificationError, InvalidHashError, ValueError) as exc:
            logger.warning("Stored password hash could not be verified (%s)", type(exc).__name__)
            return False


def password_needs_rehash(password_hash: str) -> bool:
    """Whether the hash uses outdated parameters. Call only after a successful verify."""
    return _hasher.check_needs_rehash(password_hash)


def _get_dummy_hash() -> str:
    global _dummy_hash
    with _dummy_hash_lock:
        if _dummy_hash is None:
            _dummy_hash = _hasher.hash(secrets.token_urlsafe(32))
        return _dummy_hash


def warm_up_password_hashing() -> None:
    """Create the dummy hash ahead of the first request that needs it (call at startup)."""
    with _hash_slots:
        _get_dummy_hash()


def verify_dummy_password_sync(password: str) -> None:
    """Spend the same time as a real verification, for an email with no account."""
    with _hash_slots, contextlib.suppress(VerifyMismatchError):
        _hasher.verify(_get_dummy_hash(), _password_bytes(password))


async def hash_password(password: str) -> str:
    return await anyio.to_thread.run_sync(hash_password_sync, password)


async def verify_password(password_hash: str, password: str) -> bool:
    return await anyio.to_thread.run_sync(verify_password_sync, password_hash, password)


async def verify_dummy_password(password: str) -> None:
    await anyio.to_thread.run_sync(verify_dummy_password_sync, password)


# --- Access tokens --------------------------------------------------------------------------

JWT_ALGORITHM = "HS256"
JWT_ISSUER = "reorderly"
JWT_AUDIENCE = "reorderly-api"
ACCESS_TOKEN_TYPE = "access"

_REQUIRED_CLAIMS = ["sub", "role", "type", "iat", "exp", "jti", "iss", "aud"]

# Timestamp claims Reorderly checks the type of. iat and exp are required; nbf is never
# issued, but PyJWT honours it if present, so its type is held to the same rule.
_TIMESTAMP_CLAIMS = ("iat", "exp", "nbf")


def _is_integer_timestamp(value: object) -> bool:
    """Only a real JSON integer. Excludes bool (an int subclass), float and numeric strings,
    all of which PyJWT 2.15 would otherwise coerce with int()."""
    return type(value) is int


class AccessTokenError(Exception):
    """An access token was not accepted."""


class AccessTokenExpiredError(AccessTokenError):
    pass


class InvalidAccessTokenError(AccessTokenError):
    pass


@dataclass(frozen=True)
class IssuedAccessToken:
    token: str = field(repr=False)
    expires_at: datetime
    expires_in: int


@dataclass(frozen=True)
class AccessTokenClaims:
    user_id: uuid.UUID
    role: str
    jti: str
    issued_at: datetime
    expires_at: datetime


def create_access_token(
    *, user_id: uuid.UUID, role: str, settings: Settings, now: datetime | None = None
) -> IssuedAccessToken:
    now = now or datetime.now(UTC)
    if now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    issued_at = int(now.timestamp())
    lifetime = settings.jwt_access_token_ttl_seconds
    expires_at = issued_at + lifetime
    claims = {
        "sub": str(user_id),
        "role": role,
        "type": ACCESS_TOKEN_TYPE,
        "iat": issued_at,
        "exp": expires_at,
        "jti": uuid.uuid4().hex,
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
    }
    token = jwt.encode(claims, settings.jwt_secret, algorithm=JWT_ALGORITHM)
    return IssuedAccessToken(
        token=token, expires_at=datetime.fromtimestamp(expires_at, UTC), expires_in=lifetime
    )


def decode_access_token(token: str, settings: Settings) -> AccessTokenClaims:
    """Verify signature, lifetime, issuer, audience and type, and return the claims.

    Raises ``AccessTokenExpiredError`` or ``InvalidAccessTokenError``. The ``role`` claim is
    informational only: authorisation uses the database role.
    """
    # "from None": library messages can quote parts of the rejected token.
    try:
        # Pass 1: signature, algorithm, issuer, audience and required claims, with the time
        # checks off, so timestamp types are checked before any value is read as a time.
        # Reorderly issues only integer timestamps (create_access_token).
        unchecked_times = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[JWT_ALGORITHM],
            audience=JWT_AUDIENCE,
            issuer=JWT_ISSUER,
            options={
                "require": _REQUIRED_CLAIMS,
                "strict_aud": True,
                "verify_exp": False,
                "verify_iat": False,
                "verify_nbf": False,
            },
        )
        for name in _TIMESTAMP_CLAIMS:
            if name in unchecked_times and not _is_integer_timestamp(unchecked_times[name]):
                raise InvalidAccessTokenError("Access token is invalid")
        # Pass 2: the complete validation, including expiry and issued-in-the-future.
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[JWT_ALGORITHM],
            audience=JWT_AUDIENCE,
            issuer=JWT_ISSUER,
            options={"require": _REQUIRED_CLAIMS, "strict_aud": True},
        )
        if claims["type"] != ACCESS_TOKEN_TYPE:
            raise InvalidAccessTokenError("Access token is invalid")
        subject, role, jti = claims["sub"], claims["role"], claims["jti"]
        if not all(isinstance(value, str) and value for value in (subject, role, jti)):
            raise InvalidAccessTokenError("Access token is invalid")
        return AccessTokenClaims(
            user_id=uuid.UUID(subject),
            role=role,
            jti=jti,
            issued_at=datetime.fromtimestamp(claims["iat"], UTC),
            expires_at=datetime.fromtimestamp(claims["exp"], UTC),
        )
    except jwt.ExpiredSignatureError:
        raise AccessTokenExpiredError("Access token has expired") from None
    # RecursionError: a deeply nested header is parsed before the signature is checked.
    except (jwt.PyJWTError, ValueError, TypeError, ArithmeticError, OSError, RecursionError):
        raise InvalidAccessTokenError("Access token is invalid") from None


# --- Refresh tokens -------------------------------------------------------------------------


def generate_refresh_token() -> str:
    """An opaque random value carrying 256 bits of entropy."""
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> str:
    """SHA-256 hex digest; only this is ever stored."""
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()
