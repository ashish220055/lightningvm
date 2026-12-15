"""VM lifecycle API router."""

import asyncio
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.dependencies import (
    get_app_settings,
    get_client_ip,
    get_current_user,
    get_db,
    rate_limit,
)
from app.core.exceptions import AppError
from app.db.models.user import User
from app.integrations.vm_runtime import VMRuntimeAdapter
from app.modules.vms.schemas import (
    CreateVmRequest,
    VmAcceptedResponse,
    VmDetailResponse,
    VmEventResponse,
    VmListResponse,
)
from app.modules.vms.service import (
    create_vm_request,
    get_vm_detail,
    list_user_vms,
    list_vm_events,
    request_vm_delete,
)

router = APIRouter(prefix="/vms", tags=["vms"])


def _get_runtime(request: Request) -> VMRuntimeAdapter:
    return request.app.state.vm_runtime


def _get_background_tasks(request: Request) -> set[asyncio.Task[None]]:
    return request.app.state.background_tasks


@router.post(
    "",
    response_model=VmAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit("api_vms_create", lambda s: s.api_rate_limit_per_minute))],
)
async def create_vm(
    payload: CreateVmRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> VmAcceptedResponse:
    """Create a microVM asynchronously and return HTTP 202 Accepted."""
    if not idempotency_key or not idempotency_key.strip():
        raise AppError(
            code="MISSING_IDEMPOTENCY_KEY",
            message="Idempotency-Key header is required",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    cleaned_key = idempotency_key.strip()
    if len(cleaned_key) > 128:
        raise AppError(
            code="INVALID_IDEMPOTENCY_KEY",
            message="Idempotency-Key must be at most 128 characters",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    return await create_vm_request(
        db,
        request.app.state.db_session_factory,
        _get_runtime(request),
        settings,
        user=current_user,
        payload=payload,
        idempotency_key=cleaned_key,
        request_id=str(getattr(request.state, "request_id", "")),
        source_ip=get_client_ip(request),
        background_tasks=_get_background_tasks(request),
        redis=getattr(request.app.state, "redis", None),
    )


@router.get(
    "",
    response_model=VmListResponse,
    dependencies=[Depends(rate_limit("api_vms_list", lambda s: s.api_rate_limit_per_minute))],
)
async def list_vms(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> VmListResponse:
    """List the caller's VMs using cursor pagination."""
    return await list_user_vms(
        db,
        _get_runtime(request),
        user_id=current_user.id,
        limit=limit,
        cursor=cursor,
    )


@router.get(
    "/{vm_id}",
    response_model=VmDetailResponse,
    dependencies=[Depends(rate_limit("api_vms_get", lambda s: s.api_rate_limit_per_minute))],
)
async def get_vm(
    vm_id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> VmDetailResponse:
    """Get current VM state, timestamps, and runtime mode."""
    return await get_vm_detail(
        db,
        _get_runtime(request),
        vm_id=vm_id,
        current_user=current_user,
        source_ip=get_client_ip(request),
    )


@router.delete(
    "/{vm_id}",
    response_model=VmAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit("api_vms_delete", lambda s: s.api_rate_limit_per_minute))],
)
async def delete_vm(
    vm_id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> VmAcceptedResponse:
    """Request asynchronous VM stop and resource cleanup."""
    return await request_vm_delete(
        db,
        request.app.state.db_session_factory,
        _get_runtime(request),
        settings,
        vm_id=vm_id,
        current_user=current_user,
        request_id=str(getattr(request.state, "request_id", "")),
        source_ip=get_client_ip(request),
        background_tasks=_get_background_tasks(request),
        redis=getattr(request.app.state, "redis", None),
    )


@router.get(
    "/{vm_id}/events",
    response_model=list[VmEventResponse],
    dependencies=[Depends(rate_limit("api_vms_events", lambda s: s.api_rate_limit_per_minute))],
)
async def get_vm_events(
    vm_id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[VmEventResponse]:
    """List chronological lifecycle events for a VM."""
    return await list_vm_events(
        db,
        vm_id=vm_id,
        current_user=current_user,
        source_ip=get_client_ip(request),
    )
