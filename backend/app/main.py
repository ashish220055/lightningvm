"""FastAPI application entrypoint for the LightningVM Control Plane."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.health import router as health_router
from app.core.config import Settings, get_settings
from app.core.exceptions import RequestContextMiddleware, register_exception_handlers
from app.core.logging import configure_logging
from app.db.session import create_engine_and_sessionmaker
from app.integrations.redis import create_redis_client
from app.modules.api_keys.router import router as api_keys_router
from app.modules.auth.router import router as auth_router
from app.modules.metrics.router import router as metrics_router
from app.modules.metrics.service import CONTROL_PLANE_BUILD_INFO
from app.modules.users.router import router as users_router

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the LightningVM FastAPI application."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        app_instance.state.settings = resolved_settings
        engine, session_factory = create_engine_and_sessionmaker(resolved_settings)
        redis_client = create_redis_client(resolved_settings.redis_url)

        app_instance.state.db_engine = engine
        app_instance.state.db_session_factory = session_factory
        app_instance.state.redis = redis_client

        CONTROL_PLANE_BUILD_INFO.labels(
            environment=resolved_settings.environment,
            vm_runtime=resolved_settings.vm_runtime,
        ).set(1)

        logger.info(
            "control_plane_started",
            extra={
                "environment": resolved_settings.environment,
                "vm_runtime": resolved_settings.vm_runtime,
                "api_prefix": resolved_settings.api_prefix,
            },
        )
        try:
            yield
        finally:
            await redis_client.aclose()
            await engine.dispose()
            logger.info("control_plane_stopped")

    application = FastAPI(
        title=resolved_settings.app_name,
        version="0.1.0",
        docs_url=f"{resolved_settings.api_prefix}/docs",
        redoc_url=f"{resolved_settings.api_prefix}/redoc",
        openapi_url=f"{resolved_settings.api_prefix}/openapi.json",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.add_middleware(RequestContextMiddleware)
    register_exception_handlers(application)

    # Unauthenticated root-level infrastructure routes
    application.include_router(health_router)
    application.include_router(metrics_router)

    # Versioned business API router (populated in Milestones 2-6)
    api_v1_router = APIRouter(prefix=resolved_settings.api_prefix)
    api_v1_router.include_router(auth_router)
    api_v1_router.include_router(users_router)
    api_v1_router.include_router(api_keys_router)
    application.include_router(api_v1_router)

    return application


app = create_app()
