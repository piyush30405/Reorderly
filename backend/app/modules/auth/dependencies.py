"""Request authentication and role checks (docs/adr/0006 A6, A8).

``get_current_user`` verifies the bearer access token, then loads the user **from the
database** on every request: a deactivated account or a changed role takes effect at once.
Authorisation always uses the database role; the token's ``role`` claim is informational.

The user is read in its own short session, so no transaction stays open while the route
does its work (for example hashing a new password).
"""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select

from app.core.database import DatabaseDep
from app.core.security import AccessTokenError, AccessTokenExpiredError, decode_access_token
from app.modules.auth.errors import ForbiddenError, TokenExpiredError, UnauthorizedError
from app.modules.auth.models import User, UserRole
from app.modules.auth.service import AuthenticatedUser

# A real access token is a few hundred characters; anything far longer is refused unparsed.
MAX_AUTHORIZATION_HEADER_LENGTH = 4096


def _bearer_token(request: Request) -> str:
    header = request.headers.get("Authorization")
    if not header or len(header) > MAX_AUTHORIZATION_HEADER_LENGTH:
        raise UnauthorizedError()
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token or " " in token:
        raise UnauthorizedError()
    return token


async def get_current_user(request: Request, database: DatabaseDep) -> AuthenticatedUser:
    """The signed-in user, freshly read. 401 if the token or the account is not valid."""
    token = _bearer_token(request)
    try:
        claims = decode_access_token(token, request.app.state.settings)
    except AccessTokenExpiredError:
        raise TokenExpiredError() from None
    except AccessTokenError:
        raise UnauthorizedError() from None

    async with database.session_factory() as session:
        row = (
            await session.execute(
                select(User.id, User.full_name, User.email, User.role, User.is_active).where(
                    User.id == claims.user_id
                )
            )
        ).one_or_none()
    if row is None or not row.is_active:
        # Same response for a removed and an inactive account (A8).
        raise UnauthorizedError()
    return AuthenticatedUser(
        id=row.id,
        full_name=row.full_name,
        email=row.email,
        role=UserRole(row.role),
        is_active=row.is_active,
    )


CurrentUser = Annotated[AuthenticatedUser, Depends(get_current_user)]


def require_roles(*roles: UserRole) -> Callable[..., Awaitable[AuthenticatedUser]]:
    """Dependency: the current user, who must have one of ``roles`` (in the database)."""
    if not roles:
        raise ValueError("require_roles needs at least one role")
    allowed = frozenset(roles)

    async def check(user: CurrentUser) -> AuthenticatedUser:
        if user.role not in allowed:
            raise ForbiddenError()
        return user

    return check
