"""Sign-in (docs/adr/0006 "Login sequence"; Phase 2 specification section 5.7).

1. **Reserve** an attempt (``login_attempts.reserve``), or answer 429.
2. **Verify** the password with no transaction open, against the hash read a moment
   earlier (``H1``). If it is correct and outdated, compute the upgraded hash now too.
3. **Lock** the user row ``FOR NO KEY UPDATE`` in a short transaction and read
   ``password_hash`` (``H2``) and ``is_active`` again.
4. **Decide:** inactive → failed login; ``H2 == H1`` → proceed, storing the upgrade if any;
   ``H2 != H1`` → end the transaction (releasing the lock), verify the password against
   ``H2`` with no transaction open, and go back to step 3 with ``H2`` as the verified hash.
   Another correct login that upgraded the hash passes; a password reset does not. At most
   ``MAX_LOCK_ROUNDS`` locked rounds, then 503 with nothing committed.
5. **Complete:** clear the attempts and write ``auth.login_succeeded`` in the same
   transaction, then issue the access token.

Argon2 never runs while a transaction is open or the row is locked, so a slow hash can never
hold a row lock (ADR 0006 "Login sequence", "Why Argon2id never runs inside a transaction").

Refresh-token sessions (and their cookie) are created in this transaction from milestone M4.
"""

import ipaddress
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import ServiceUnavailableError
from app.core.locks import is_lock_timeout, set_lock_timeout
from app.core.security import (
    IssuedAccessToken,
    PasswordPolicyError,
    create_access_token,
    hash_password,
    password_needs_rehash,
    verify_dummy_password,
    verify_password,
)
from app.modules.audit.service import AuditAction, looks_like_credential, record
from app.modules.auth import login_attempts
from app.modules.auth.errors import InvalidCredentialsError
from app.modules.auth.models import User, UserRole

logger = logging.getLogger(__name__)

# Audit rows keep at most this much of a User-Agent header.
MAX_USER_AGENT_LENGTH = 512
# Used when the server cannot tell the client's address (no peer, or not an IP).
UNKNOWN_CLIENT_IP = "0.0.0.0"
# Locked rounds before giving up when the hash keeps changing between checks. Each change
# needs a concurrent password write, so more than one extra round is already unusual.
MAX_LOCK_ROUNDS = 3


@dataclass(frozen=True)
class ClientInfo:
    """Where a request came from. ``ip`` is always a valid, normalised IP address."""

    ip: str
    user_agent: str | None

    @classmethod
    def from_peer(cls, host: str | None, user_agent: str | None) -> "ClientInfo":
        # The direct peer only: Uvicorn runs with --no-proxy-headers (ADR 0006).
        try:
            ip = str(ipaddress.ip_address(host)) if host else UNKNOWN_CLIENT_IP
        except ValueError:
            ip = UNKNOWN_CLIENT_IP
        return cls(ip=ip, user_agent=user_agent)

    def audit_context(self) -> dict[str, Any]:
        """Request metadata for authentication audit events (the allowlisted fields only)."""
        user_agent = self.user_agent
        if user_agent is not None:
            user_agent = user_agent[:MAX_USER_AGENT_LENGTH]
            if looks_like_credential(user_agent):
                user_agent = "[redacted]"
        return {"ip_address": self.ip, "user_agent": user_agent}


@dataclass(frozen=True)
class AuthenticatedUser:
    id: uuid.UUID
    full_name: str
    email: str
    role: UserRole
    is_active: bool


@dataclass(frozen=True)
class LoginResult:
    user: AuthenticatedUser
    access_token: IssuedAccessToken


async def login(
    session: AsyncSession,
    settings: Settings,
    *,
    email: str,
    password: str,
    client: ClientInfo,
) -> LoginResult:
    """Authenticate ``email`` and ``password`` and issue an access token.

    ``email`` must already be normalised. Raises ``InvalidCredentialsError`` (401, the same
    for an unknown email, a wrong password and an inactive account),
    ``LoginRateLimitedError`` (429) or ``ServiceUnavailableError`` (503, a lock not obtained).
    The session must not be in a transaction: each step manages its own.
    """
    context = client.audit_context()
    try:
        attempt_id = await login_attempts.reserve(
            session, settings, email=email, ip=client.ip, audit_context=context
        )
    except DBAPIError as exc:
        if is_lock_timeout(exc):
            logger.warning("Login: attempt lock not obtained in time")
            raise ServiceUnavailableError() from None
        raise

    async def fail(user_id: uuid.UUID | None) -> InvalidCredentialsError:
        try:
            await login_attempts.record_failure(
                session, settings, attempt_id=attempt_id, user_id=user_id, audit_context=context
            )
        except DBAPIError as exc:
            if is_lock_timeout(exc):
                # The reservation stays counted (in progress), so nothing is gained by it.
                logger.warning("Login: could not record a failed attempt in time")
                raise ServiceUnavailableError() from None
            raise
        return InvalidCredentialsError()

    # Step 2: a short read, then verification with no transaction open.
    async with session.begin():
        observed = (
            await session.execute(
                select(User.id, User.password_hash, User.is_active).where(User.email == email)
            )
        ).one_or_none()
    if observed is None:
        await verify_dummy_password(password)  # same cost as a real check: no enumeration
        raise await fail(None)
    if not await verify_password(observed.password_hash, password):
        raise await fail(observed.id)
    if not observed.is_active:
        raise await fail(observed.id)
    # The hash the password is known to match. Argon2 work happens only out here, never
    # inside a transaction or while the row is locked.
    verified_hash = observed.password_hash
    upgraded_hash = await _upgraded_hash(verified_hash, password)

    # Steps 3 to 5: a short locked transaction that commits only if the row still holds
    # verified_hash. If the hash changed, the transaction ends (releasing the lock), the
    # new hash is verified outside it, and the lock is taken again: a bounded loop.
    for locked_round in range(1, MAX_LOCK_ROUNDS + 1):
        changed_hash: str | None = None
        try:
            async with session.begin():
                await set_lock_timeout(session)
                current = (
                    await session.execute(
                        select(
                            User.id,
                            User.full_name,
                            User.email,
                            User.role,
                            User.is_active,
                            User.password_hash,
                        )
                        .where(User.id == observed.id)
                        # FOR NO KEY UPDATE, never FOR UPDATE (ADR 0006 "Lock strategy").
                        .with_for_update(key_share=True)
                    )
                ).one_or_none()
                if current is None or not current.is_active:
                    pass  # decided after the transaction: a failed login
                elif current.password_hash != verified_hash:
                    changed_hash = current.password_hash  # nothing written; lock released
                else:
                    if upgraded_hash is not None:
                        await session.execute(
                            update(User)
                            .where(User.id == current.id)
                            .values(password_hash=upgraded_hash)
                        )
                    await login_attempts.clear_after_success(
                        session, attempt_id=attempt_id, email=email, ip=client.ip
                    )
                    await record(
                        session,
                        action=AuditAction.AUTH_LOGIN_SUCCEEDED,
                        entity_type="user",
                        entity_id=current.id,
                        actor_id=current.id,
                        new_values=context,
                    )
        except DBAPIError as exc:
            if is_lock_timeout(exc):
                # Nothing changed. The reservation stays counted until the window passes,
                # like any interrupted attempt (ADR 0006).
                logger.warning("Login: user row lock not obtained in time")
                raise ServiceUnavailableError() from None
            raise

        if current is None or not current.is_active:
            raise await fail(observed.id)
        if changed_hash is None:
            break  # committed: the session's state was confirmed under the lock
        if locked_round == MAX_LOCK_ROUNDS:
            # The hash kept changing between checks. Nothing was committed; the reservation
            # stays counted (in progress), and the client may simply try again.
            logger.warning(
                "Login: password hash kept changing; gave up after %d rounds", MAX_LOCK_ROUNDS
            )
            raise ServiceUnavailableError()
        # The hash changed since it was verified: a concurrent correct login upgraded it
        # (same password, so this matches) or the password was reset (the old one does
        # not). Checked with no transaction open; the loop then re-confirms under the lock.
        if not await verify_password(changed_hash, password):
            raise await fail(observed.id)
        verified_hash = changed_hash
        upgraded_hash = await _upgraded_hash(verified_hash, password)

    user = AuthenticatedUser(
        id=current.id,
        full_name=current.full_name,
        email=current.email,
        role=UserRole(current.role),
        is_active=current.is_active,
    )
    token = create_access_token(user_id=user.id, role=user.role.value, settings=settings)
    return LoginResult(user=user, access_token=token)


async def _upgraded_hash(password_hash: str, password: str) -> str | None:
    """A hash with current parameters, if the stored one is outdated (computed unlocked)."""
    if not password_needs_rehash(password_hash):
        return None
    try:
        return await hash_password(password)
    except PasswordPolicyError:
        # A password set under an older policy still signs in; it is simply not rehashed.
        return None
