"""FastAPI application factory."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio.to_thread
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import Settings, get_settings
from app.core.database import Database
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.core.migrations import expected_head_revisions
from app.core.security import warm_up_password_hashing
from app.modules.auth.routes import router as auth_router
from app.modules.health.routes import router as health_router
from app.modules.products.routes import categories_router, products_router
from app.modules.settings.routes import router as settings_router

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    if settings.jwt_secret_key_generated:
        logger.warning(
            "JWT_SECRET_KEY is not set: generated a random signing key for this process. "
            "Access tokens become invalid when the process restarts. To keep them valid, set "
            "JWT_SECRET_KEY (at least 32 characters), for example in .env."
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            # Create the dummy hash now, so the first sign-in with an unknown email does
            # not take noticeably longer than other failed sign-ins (ADR 0006 "Passwords").
            await anyio.to_thread.run_sync(warm_up_password_hashing)
            yield
        finally:
            # Dispose on every shutdown path, including one that exits via an exception.
            await app.state.database.dispose()

    app = FastAPI(
        title=f"{settings.app_name} API",
        version=settings.app_version,
        openapi_url=f"{settings.api_v1_prefix}/openapi.json",
        docs_url=f"{settings.api_v1_prefix}/docs",
        redoc_url=None,
        lifespan=lifespan,
    )

    # Resources are created eagerly (no I/O happens here) so the app also works under
    # test transports that do not run the lifespan.
    app.state.settings = settings
    app.state.database = Database(settings)
    app.state.expected_heads = expected_head_revisions()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    register_error_handlers(app)

    app.include_router(health_router, prefix=settings.api_v1_prefix)
    app.include_router(auth_router, prefix=settings.api_v1_prefix)
    app.include_router(categories_router, prefix=settings.api_v1_prefix)
    app.include_router(products_router, prefix=settings.api_v1_prefix)
    app.include_router(settings_router, prefix=settings.api_v1_prefix)
    return app


def __getattr__(name: str) -> FastAPI:
    # `uvicorn app.main:app` builds the app lazily, so importing this module (e.g. in tests)
    # does not require DATABASE_URL to be set.
    if name == "app":
        application = create_app()
        globals()["app"] = application
        return application
    raise AttributeError(name)
