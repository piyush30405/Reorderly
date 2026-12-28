"""Health endpoints.

* ``GET /health``       liveness: the process is up. Never touches the database.
* ``GET /health/ready`` readiness: the database answers and migrations are at head.
                        Returns 503 when not ready so orchestrators can gate traffic.
"""

from datetime import UTC, datetime

from fastapi import APIRouter, Request, Response, status

from app.core.database import DatabaseDep
from app.core.json_body import DecimalJSONRoute
from app.modules.health.schemas import LivenessResponse, ReadinessResponse
from app.modules.health.service import check_readiness

router = APIRouter(prefix="/health", tags=["health"], route_class=DecimalJSONRoute)


@router.get("", response_model=LivenessResponse)
async def liveness(request: Request) -> LivenessResponse:
    settings = request.app.state.settings
    return LivenessResponse(
        status="ok",
        service="reorderly-backend",
        version=settings.app_version,
        environment=settings.environment,
        timestamp=datetime.now(UTC),
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse}},
)
async def readiness(
    request: Request, response: Response, database: DatabaseDep
) -> ReadinessResponse:
    result = await check_readiness(
        database.engine,
        request.app.state.expected_heads,
        request.app.state.settings.readiness_timeout_seconds,
    )
    if result.status != "ready":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return result
