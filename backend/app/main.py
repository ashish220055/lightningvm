"""FastAPI application entrypoint for the LightningVM Control Plane."""

import asyncio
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
from app.integrations.firecracker_runtime import FirecrackerRuntimeAdapter
from app.integrations.host_agent_client import HostAgentClient
from app.integrations.mock_runtime import MockRuntimeAdapter
from app.integrations.redis import create_redis_client
from app.integrations.vm_runtime import VMRuntimeAdapter
from app.modules.api_keys.router import router as api_keys_router
from app.modules.auth.router import router as auth_router
from app.modules.executions.router import router as executions_router
from app.modules.hosts.router import router as hosts_router
from app.modules.metrics.router import router as metrics_router
from app.modules.metrics.service import CONTROL_PLANE_BUILD_INFO
from app.modules.pool.service import run_pool_replenisher_loop
from app.modules.scheduler.workers import run_expiry_loop, run_reconciliation_loop
from app.modules.usage.router import router as usage_router
from app.modules.users.router import router as users_router
from app.modules.vm_images.router import router as vm_images_router
from app.modules.vm_profiles.router import router as vm_profiles_router
from app.modules.vms.router import router as vms_router
from app.websocket.router import router as ws_router

logger = logging.getLogger(__name__)


def _build_runtime_adapter(settings: Settings) -> VMRuntimeAdapter:
    if settings.vm_runtime == "mock":
        return MockRuntimeAdapter()
    client = HostAgentClient(
        base_url=settings.host_agent_url,
        shared_token=settings.host_agent_shared_token.get_secret_value(),
        hmac_secret=settings.host_agent_hmac_secret.get_secret_value(),
        tls_ca_file=settings.host_agent_tls_ca_file,
        tls_cert_file=settings.host_agent_tls_cert_file,
        tls_key_file=settings.host_agent_tls_key_file,
    )
    return FirecrackerRuntimeAdapter(client)


def create_app(
    settings: Settings | None = None,
    *,
    runtime_adapter: VMRuntimeAdapter | None = None,
) -> FastAPI:
    """Create and configure the LightningVM FastAPI application."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        app_instance.state.settings = resolved_settings
        engine, session_factory = create_engine_and_sessionmaker(resolved_settings)
        redis_client = create_redis_client(resolved_settings.redis_url)
        runtime = runtime_adapter or _build_runtime_adapter(resolved_settings)
        background_tasks: set[asyncio.Task[None]] = set()

        app_instance.state.db_engine = engine
        app_instance.state.db_session_factory = session_factory
        app_instance.state.redis = redis_client
        app_instance.state.vm_runtime = runtime
        app_instance.state.background_tasks = background_tasks

        CONTROL_PLANE_BUILD_INFO.labels(
            environment=resolved_settings.environment,
            vm_runtime=runtime.runtime_name,
        ).set(1)

        logger.info(
            "control_plane_started",
            extra={
                "environment": resolved_settings.environment,
                "vm_runtime": runtime.runtime_name,
                "is_simulated": runtime.is_simulated,
                "api_prefix": resolved_settings.api_prefix,
            },
        )
        worker_tasks: list[asyncio.Task[None]] = []
        if resolved_settings.enable_background_workers:
            worker_tasks.append(
                asyncio.create_task(
                    run_expiry_loop(
                        session_factory,
                        runtime,
                        resolved_settings.expiry_worker_interval_seconds,
                        redis=redis_client,
                    )
                )
            )
            worker_tasks.append(
                asyncio.create_task(
                    run_reconciliation_loop(
                        session_factory,
                        runtime,
                        resolved_settings,
                        resolved_settings.reconciler_worker_interval_seconds,
                        redis=redis_client,
                    )
                )
            )
            if (
                resolved_settings.enable_prewarmed_pool
                and resolved_settings.prewarmed_pool_size > 0
            ):
                worker_tasks.append(
                    asyncio.create_task(
                        run_pool_replenisher_loop(
                            session_factory,
                            runtime,
                            resolved_settings,
                        )
                    )
                )
        try:
            yield
        finally:
            for worker in worker_tasks:
                worker.cancel()
            if worker_tasks:
                await asyncio.gather(*worker_tasks, return_exceptions=True)
            if background_tasks:
                pending = list(background_tasks)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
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

    # Unauthenticated root-level infrastructure routes & private internal host routes
    application.include_router(health_router)
    application.include_router(metrics_router)
    application.include_router(hosts_router)

    # Versioned business API router
    api_v1_router = APIRouter(prefix=resolved_settings.api_prefix)
    api_v1_router.include_router(auth_router)
    api_v1_router.include_router(users_router)
    api_v1_router.include_router(api_keys_router)
    api_v1_router.include_router(vm_profiles_router)
    api_v1_router.include_router(vm_images_router)
    api_v1_router.include_router(vms_router)
    api_v1_router.include_router(executions_router)
    api_v1_router.include_router(usage_router)
    api_v1_router.include_router(ws_router)
    application.include_router(api_v1_router)

    return application


app = create_app()
