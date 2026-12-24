"""Authentication and authorisation errors (docs/adr/0006; Phase 2 specification section 4).

Messages are deliberately generic: none says whether an email exists, an account is
inactive, or which token check failed.
"""

from fastapi import status

from app.core.errors import AppError

# RFC 6750: a 401 for a bearer-protected resource names the scheme.
_BEARER_CHALLENGE = {"WWW-Authenticate": "Bearer"}


class InvalidCredentialsError(AppError):
    """Unknown email, wrong password and inactive account all look the same."""

    status_code = status.HTTP_401_UNAUTHORIZED
    code = "invalid_credentials"

    def __init__(self) -> None:
        super().__init__("Email or password is incorrect.")


class LoginRateLimitedError(AppError):
    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    code = "rate_limited"

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__(
            "Too many sign-in attempts. Please wait before trying again.",
            headers={"Retry-After": str(retry_after_seconds)},
        )


class UnauthorizedError(AppError):
    """Missing, malformed or invalid access token, or a user who no longer may sign in."""

    status_code = status.HTTP_401_UNAUTHORIZED
    code = "unauthorized"

    def __init__(self) -> None:
        super().__init__("Authentication required.", headers=_BEARER_CHALLENGE)


class TokenExpiredError(AppError):
    status_code = status.HTTP_401_UNAUTHORIZED
    code = "token_expired"

    def __init__(self) -> None:
        super().__init__(
            "The access token has expired.",
            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
        )


class ForbiddenError(AppError):
    status_code = status.HTTP_403_FORBIDDEN
    code = "forbidden"

    def __init__(self) -> None:
        super().__init__("You do not have permission to do this.")
