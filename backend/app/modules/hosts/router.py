"""Private internal Control Plane APIs for Host Agent registration and heartbeats."""

import hmac
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.dependencies import get_app_settings, get_client_ip, get_db
from app.core.exceptions import AppError
from app.modules.hosts.schemas import (
    HostHeartbeatRequest,
    HostHeartbeatResponse,
    HostReconcileRequest,
    HostReconcileResponse,
    HostRegisterRequest,
    HostRegisterResponse,
    HostStatusUpdateRequest,
    HostSummaryResponse,
)
from app.modules.hosts.service import (
    list_hosts,
    reconcile_host_vms,
    record_host_heartbeat,
    register_host,
    update_host_status,
)

router = APIRouter(prefix="/internal/hosts", tags=["internal-hosts"])

_agent_bearer = HTTPBearer(auto_error=False)


def verify_host_agent_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(_agent_bearer),
    settings: Settings = Depends(get_app_settings),
) -> None:
    """Authenticate internal Host Agent requests using constant-time token comparison."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise AppError(
            code="UNAUTHORIZED",
            message="Host agent authentication required",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    expected = settings.host_agent_shared_token.get_secret_value()
    provided = credentials.credentials.strip()
    if not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        raise AppError(
            code="UNAUTHORIZED",
            message="Invalid host agent credentials",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )


@router.post(
    "/register",
    response_model=HostRegisterResponse,
    dependencies=[Depends(verify_host_agent_token)],
    include_in_schema=False,
)
async def register(
    payload: HostRegisterRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> HostRegisterResponse:
    """Register or refresh a Linux/KVM Host Agent."""
    return await register_host(db, payload, source_ip=get_client_ip(request))


@router.post(
    "/{host_id}/heartbeat",
    response_model=HostHeartbeatResponse,
    dependencies=[Depends(verify_host_agent_token)],
    include_in_schema=False,
)
async def heartbeat(
    host_id: UUID,
    payload: HostHeartbeatRequest,
    db: AsyncSession = Depends(get_db),
) -> HostHeartbeatResponse:
    """Record a Host Agent capacity heartbeat."""
    return await record_host_heartbeat(db, host_id, payload)


@router.post(
    "/{host_id}/reconcile",
    response_model=HostReconcileResponse,
    dependencies=[Depends(verify_host_agent_token)],
    include_in_schema=False,
)
async def reconcile(
    host_id: UUID,
    payload: HostReconcileRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> HostReconcileResponse:
    """Reconcile Control Plane VMs against a Host Agent's local VM inventory."""
    return await reconcile_host_vms(db, host_id, payload, source_ip=get_client_ip(request))


@router.get(
    "",
    response_model=list[HostSummaryResponse],
    dependencies=[Depends(verify_host_agent_token)],
    include_in_schema=False,
)
async def get_hosts(db: AsyncSession = Depends(get_db)) -> list[HostSummaryResponse]:
    """List registered compute hosts and their capacity reservations."""
    return await list_hosts(db)


@router.post(
    "/{host_id}/status",
    response_model=HostSummaryResponse,
    dependencies=[Depends(verify_host_agent_token)],
    include_in_schema=False,
)
async def set_host_status(
    host_id: UUID,
    payload: HostStatusUpdateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> HostSummaryResponse:
    """Transition host operational status (online, offline, draining, maintenance)."""
    return await update_host_status(db, host_id, payload, source_ip=get_client_ip(request))
