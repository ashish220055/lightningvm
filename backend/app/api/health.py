"""Root-level unauthenticated liveness and readiness endpoints."""

import asyncio
from typing import Literal

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.core.config import get_settings
from app.db.session import check_database_health
from app.integrations.redis import check_redis_health
from app.modules.metrics.service import DEPENDENCY_HEALTHY

router = APIRouter(tags=["infrastructure"])


class LivenessResponse(BaseModel):
    """Process liveness response payload."""

    status: Literal["alive"] = "alive"


class ReadinessChecks(BaseModel):
    """Sanitized dependency health states."""

    database: Literal["ok", "unavailable"]
    redis: Literal["ok", "unavailable"]


class ReadinessResponse(BaseModel):
    """Control-plane readiness response payload."""

    status: Literal["ready", "not_ready"]
    checks: ReadinessChecks


@router.get(
    "/health/live",
    response_model=LivenessResponse,
    status_code=status.HTTP_200_OK,
    include_in_schema=False,
)
async def health_live() -> LivenessResponse:
    """Verify the FastAPI process is alive without querying external services."""
    return LivenessResponse(status="alive")


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    responses={
        status.HTTP_200_OK: {"model": ReadinessResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse},
    },
    include_in_schema=False,
)
async def health_ready(request: Request) -> JSONResponse:
    """Verify PostgreSQL and Redis availability without leaking internal details."""
    settings = getattr(request.app.state, "settings", None) or get_settings()
    timeout = settings.readiness_check_timeout_seconds

    engine = getattr(request.app.state, "db_engine", None)
    redis_client = getattr(request.app.state, "redis", None)

    db_ok, redis_ok = await asyncio.gather(
        check_database_health(engine, timeout_seconds=timeout),
        check_redis_health(redis_client, timeout_seconds=timeout),
    )

    DEPENDENCY_HEALTHY.labels(dependency="postgres").set(1 if db_ok else 0)
    DEPENDENCY_HEALTHY.labels(dependency="redis").set(1 if redis_ok else 0)

    is_ready = db_ok and redis_ok
    payload = ReadinessResponse(
        status="ready" if is_ready else "not_ready",
        checks=ReadinessChecks(
            database="ok" if db_ok else "unavailable",
            redis="ok" if redis_ok else "unavailable",
        ),
    )
    return JSONResponse(
        status_code=(status.HTTP_200_OK if is_ready else status.HTTP_503_SERVICE_UNAVAILABLE),
        content=payload.model_dump(),
    )
