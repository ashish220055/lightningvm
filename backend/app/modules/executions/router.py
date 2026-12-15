"""API router for bounded guest command executions."""

import asyncio
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.dependencies import (
    get_app_settings,
    get_client_ip,
    get_current_user,
    get_db,
    rate_limit,
)
from app.db.models.user import User
from app.integrations.vm_runtime import VMRuntimeAdapter
from app.modules.executions.schemas import (
    CreateExecutionRequest,
    ExecutionAcceptedResponse,
    ExecutionDetailResponse,
)
from app.modules.executions.service import (
    cancel_execution_request,
    get_execution_detail,
    list_vm_executions,
    submit_execution,
)

router = APIRouter(tags=["executions"])


def _get_runtime(request: Request) -> VMRuntimeAdapter:
    return request.app.state.vm_runtime


def _get_background_tasks(request: Request) -> set[asyncio.Task[None]]:
    return request.app.state.background_tasks


@router.post(
    "/vms/{vm_id}/executions",
    response_model=ExecutionAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[
        Depends(rate_limit("api_executions_create", lambda s: s.api_rate_limit_per_minute))
    ],
)
async def create_execution(
    vm_id: UUID,
    payload: CreateExecutionRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> ExecutionAcceptedResponse:
    """Submit a bounded command for asynchronous execution inside a ready VM."""
    return await submit_execution(
        db,
        request.app.state.db_session_factory,
        _get_runtime(request),
        settings,
        vm_id=vm_id,
        current_user=current_user,
        payload=payload,
        idempotency_key=idempotency_key,
        request_id=str(getattr(request.state, "request_id", "")),
        source_ip=get_client_ip(request),
        background_tasks=_get_background_tasks(request),
    )


@router.get(
    "/vms/{vm_id}/executions",
    response_model=list[ExecutionDetailResponse],
    dependencies=[
        Depends(rate_limit("api_executions_list", lambda s: s.api_rate_limit_per_minute))
    ],
)
async def list_executions_for_vm(
    vm_id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ExecutionDetailResponse]:
    """List recent executions for an owned VM."""
    return await list_vm_executions(
        db,
        _get_runtime(request),
        vm_id=vm_id,
        current_user=current_user,
        source_ip=get_client_ip(request),
    )


@router.get(
    "/executions/{execution_id}",
    response_model=ExecutionDetailResponse,
    dependencies=[Depends(rate_limit("api_executions_get", lambda s: s.api_rate_limit_per_minute))],
)
async def get_execution(
    execution_id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ExecutionDetailResponse:
    """Retrieve execution status, exit code, and bounded stdout/stderr."""
    return await get_execution_detail(
        db,
        _get_runtime(request),
        execution_id=execution_id,
        current_user=current_user,
        source_ip=get_client_ip(request),
    )


@router.post(
    "/executions/{execution_id}/cancel",
    response_model=ExecutionDetailResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[
        Depends(rate_limit("api_executions_cancel", lambda s: s.api_rate_limit_per_minute))
    ],
)
async def cancel_execution(
    execution_id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ExecutionDetailResponse:
    """Request cancellation of a queued or running execution."""
    return await cancel_execution_request(
        db,
        _get_runtime(request),
        execution_id=execution_id,
        current_user=current_user,
        request_id=str(getattr(request.state, "request_id", "")),
        source_ip=get_client_ip(request),
    )
