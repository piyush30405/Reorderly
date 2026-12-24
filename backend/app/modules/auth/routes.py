"""Authentication endpoints (Phase 2 specification section 4).

``POST /auth/login`` and ``GET /auth/me``. Refresh and logout, and the refresh cookie,
arrive in milestone M4.
"""

from fastapi import APIRouter, Request, Response, status

from app.core.database import SessionDep
from app.core.json_body import DecimalJSONRoute
from app.modules.auth import service
from app.modules.auth.dependencies import CurrentUser
from app.modules.auth.schemas import LoginRequest, LoginResponse, UserPublic

router = APIRouter(prefix="/auth", tags=["auth"], route_class=DecimalJSONRoute)

_ERRORS = {
    status.HTTP_401_UNAUTHORIZED: {"description": "Invalid credentials or token"},
    status.HTTP_429_TOO_MANY_REQUESTS: {"description": "Too many sign-in attempts"},
    status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "A lock was not obtained in time"},
}


def _public(user: service.AuthenticatedUser) -> UserPublic:
    return UserPublic(
        id=user.id,
        full_name=user.full_name,
        email=user.email,
        role=user.role,
        is_active=user.is_active,
    )


@router.post("/login", response_model=LoginResponse, responses=_ERRORS)
async def login(
    body: LoginRequest, request: Request, response: Response, session: SessionDep
) -> LoginResponse:
    client = service.ClientInfo.from_peer(
        request.client.host if request.client else None, request.headers.get("User-Agent")
    )
    result = await service.login(
        session,
        request.app.state.settings,
        email=body.email,
        password=body.password,
        client=client,
    )
    # The body carries a credential: never let a cache keep it.
    response.headers["Cache-Control"] = "no-store"
    return LoginResponse(
        access_token=result.access_token.token,
        expires_in=result.access_token.expires_in,
        user=_public(result.user),
    )


@router.get("/me", response_model=UserPublic, responses=_ERRORS)
async def me(user: CurrentUser, response: Response) -> UserPublic:
    response.headers["Cache-Control"] = "no-store"  # personal data
    return _public(user)
