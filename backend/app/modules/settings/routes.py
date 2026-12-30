"""``GET /settings/store`` (Phase 2 specification sections 4 and 8; ADR 0006, ADR 0007).

Any signed-in user may read it: every page needs it to format times and money, and it exposes
no secrets. Nothing changes it through the API; the values are deployment configuration
(``STORE_TIMEZONE``, ``STORE_CURRENCY``). It reads no table, takes no lock and writes no audit
row.
"""

from fastapi import APIRouter, Request, status

from app.core.json_body import DecimalJSONRoute
from app.modules.auth.dependencies import CurrentUser
from app.modules.settings.schemas import StoreSettings
from app.shared.schemas import ErrorResponse

STORE_LOCALE = "en-IN"  # ADR 0007's display locale for dates and money

router = APIRouter(prefix="/settings", tags=["settings"], route_class=DecimalJSONRoute)


@router.get(
    "/store",
    response_model=StoreSettings,
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "Not signed in, or the access token is invalid or expired",
        }
    },
)
async def store_settings(_: CurrentUser, request: Request) -> StoreSettings:
    settings = request.app.state.settings
    return StoreSettings(
        timezone=settings.store_timezone, currency=settings.store_currency, locale=STORE_LOCALE
    )
