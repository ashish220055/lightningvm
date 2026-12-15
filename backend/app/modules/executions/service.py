"""Execution submission, bounded async runtime execution, and cancellation service."""

import asyncio
import hashlib
import logging
from datetime import UTC, datetime
from uuid import UUID

from fastapi import status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.core.config import Settings
from app.core.dependencies import assert_resource_owner
from app.core.exceptions import AppError
from app.db.models.execution import Execution
from app.db.models.user import User
from app.db.models.vm import Vm
from app.integrations.vm_runtime import (
    RuntimeCancelRequest,
    RuntimeExecuteRequest,
    RuntimeOperationError,
    VMRuntimeAdapter,
)
from app.modules.audit.service import record_audit_event
from app.modules.executions.schemas import (
    CreateExecutionRequest,
    ExecutionAcceptedResponse,
    ExecutionDetailResponse,
)
from app.modules.metrics.service import EXECUTION_DURATION, EXECUTIONS_TOTAL

logger = logging.getLogger(__name__)


def _execution_payload_hash(command: str, timeout_seconds: int) -> str:
    return hashlib.sha256(f"{command}\n{timeout_seconds}".encode()).hexdigest()


def _truncate_utf8(text: str | None, max_bytes: int) -> str | None:
    if text is None:
        return None
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _to_detail_response(execution: Execution, runtime: VMRuntimeAdapter) -> ExecutionDetailResponse:
    return ExecutionDetailResponse(
        id=execution.id,
        vm_id=execution.vm_id,
        status=execution.status,
        command=execution.command,
        exit_code=execution.exit_code,
        stdout=execution.stdout,
        stderr=execution.stderr,
        duration_ms=execution.duration_ms,
        created_at=execution.created_at,
        started_at=execution.started_at,
        completed_at=execution.completed_at,
        runtime_mode=runtime.runtime_name,
        is_simulated=runtime.is_simulated,
    )


async def run_execution_async(
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    *,
    execution_id: UUID,
    vm_id: UUID,
    host_vm_id: str | None,
    command: str,
    timeout_seconds: int,
    max_output_bytes: int,
    request_id: str,
) -> None:
    """Transition execution queued -> running, call runtime, and persist bounded output."""
    async with session_factory() as db:
        execution = await db.get(Execution, execution_id)
        vm = await db.get(Vm, vm_id)
        if execution is None or execution.status != "queued":
            return
        if vm is None or vm.status != "ready":
            execution.status = "failed"
            execution.stderr = "VM is no longer in ready state"
            execution.completed_at = datetime.now(UTC)
            EXECUTIONS_TOTAL.labels(status="failed", runtime_mode=runtime.runtime_name).inc()
            await db.commit()
            return

        execution.status = "running"
        execution.started_at = datetime.now(UTC)
        host_vm_id = vm.host_vm_id or host_vm_id
        await db.commit()

    try:
        result = await runtime.execute_command(
            RuntimeExecuteRequest(
                vm_id=vm_id,
                host_vm_id=host_vm_id,
                execution_id=execution_id,
                command=command,
                timeout_seconds=timeout_seconds,
                max_output_bytes=max_output_bytes,
                request_id=request_id,
            )
        )
    except RuntimeOperationError as exc:
        async with session_factory() as db:
            execution = await db.get(Execution, execution_id)
            if execution is None or execution.status in ("cancelled", "succeeded", "timed_out"):
                return
            now = datetime.now(UTC)
            execution.status = "failed"
            execution.stderr = _truncate_utf8(exc.message, max_output_bytes)
            execution.completed_at = now
            if execution.started_at is not None:
                execution.duration_ms = max(
                    0, int((now - execution.started_at).total_seconds() * 1000)
                )
            EXECUTIONS_TOTAL.labels(status="failed", runtime_mode=runtime.runtime_name).inc()
            await db.commit()
        return
    except Exception as exc:
        logger.exception("unexpected_execution_error", extra={"execution_id": str(execution_id)})
        async with session_factory() as db:
            execution = await db.get(Execution, execution_id)
            if execution is None or execution.status == "cancelled":
                return
            execution.status = "failed"
            execution.stderr = f"Execution failed unexpectedly ({type(exc).__name__})"
            execution.completed_at = datetime.now(UTC)
            EXECUTIONS_TOTAL.labels(status="failed", runtime_mode=runtime.runtime_name).inc()
            await db.commit()
        return

    async with session_factory() as db:
        execution = await db.get(Execution, execution_id)
        if execution is None:
            return
        if execution.status == "cancelled":
            return

        if result.status == "running":
            return

        final_status = result.status
        if final_status not in ("succeeded", "failed", "timed_out", "cancelled"):
            final_status = "failed"

        execution.status = final_status
        execution.exit_code = result.exit_code
        execution.stdout = _truncate_utf8(result.stdout, max_output_bytes)
        execution.stderr = _truncate_utf8(result.stderr, max_output_bytes)
        execution.duration_ms = max(0, result.duration_ms)
        execution.completed_at = datetime.now(UTC)

        EXECUTIONS_TOTAL.labels(status=final_status, runtime_mode=result.runtime_mode).inc()
        EXECUTION_DURATION.labels(runtime_mode=result.runtime_mode).observe(
            execution.duration_ms / 1000.0
        )
        await db.commit()


async def submit_execution(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    settings: Settings,
    *,
    vm_id: UUID,
    current_user: User,
    payload: CreateExecutionRequest,
    request_id: str,
    source_ip: str | None,
    background_tasks: set[asyncio.Task[None]] | None,
    idempotency_key: str | None = None,
) -> ExecutionAcceptedResponse:
    """Validate ownership, VM ready state, idempotency, and queue bounded execution."""
    normalized_key: str | None = None
    if idempotency_key is not None:
        normalized_key = idempotency_key.strip()
        if not normalized_key or len(normalized_key) > 128:
            raise AppError(
                code="INVALID_IDEMPOTENCY_KEY",
                message="Idempotency-Key must be between 1 and 128 characters",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

    vm = await db.scalar(select(Vm).options(selectinload(Vm.profile)).where(Vm.id == vm_id))
    if vm is None:
        raise AppError(code="VM_NOT_FOUND", message="VM not found", status_code=404)

    try:
        assert_resource_owner(vm.user_id, current_user)
    except AppError:
        await record_audit_event(
            db,
            action="execution.access_denied",
            resource_type="vm",
            user_id=current_user.id,
            resource_id=vm.id,
            source_ip=source_ip,
            commit=True,
        )
        raise

    payload_hash = _execution_payload_hash(payload.command, payload.timeout_seconds)
    if normalized_key is not None:
        existing = await db.scalar(
            select(Execution).where(
                Execution.vm_id == vm.id,
                Execution.idempotency_key == normalized_key,
            )
        )
        if existing is not None:
            if existing.request_payload_hash != payload_hash:
                raise AppError(
                    code="IDEMPOTENCY_CONFLICT",
                    message="Idempotency-Key was already used with different execution parameters",
                    status_code=status.HTTP_409_CONFLICT,
                )
            return ExecutionAcceptedResponse(
                id=existing.id,
                vm_id=existing.vm_id,
                status=existing.status,
                status_url=f"{settings.api_prefix.rstrip('/')}/executions/{existing.id}",
                created_at=existing.created_at,
                runtime_mode=runtime.runtime_name,
                is_simulated=runtime.is_simulated,
            )

    if vm.status != "ready":
        raise AppError(
            code="VM_NOT_READY",
            message=f"VM must be in 'ready' state to execute commands (current: '{vm.status}')",
            status_code=status.HTTP_409_CONFLICT,
        )

    command_bytes = len(payload.command.encode("utf-8"))
    if command_bytes > settings.max_execution_command_bytes:
        raise AppError(
            code="COMMAND_TOO_LARGE",
            message=(
                f"Command exceeds maximum size of {settings.max_execution_command_bytes} bytes"
            ),
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        )

    max_timeout = vm.profile.max_execution_seconds
    if payload.timeout_seconds > max_timeout:
        raise AppError(
            code="INVALID_EXECUTION_TIMEOUT",
            message=f"timeout_seconds cannot exceed profile limit ({max_timeout}s)",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    target_vm_id = vm.id
    execution = Execution(
        vm_id=target_vm_id,
        user_id=vm.user_id,
        status="queued",
        command=payload.command,
        idempotency_key=normalized_key,
        request_payload_hash=payload_hash,
    )
    db.add(execution)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        if normalized_key is not None:
            raced = await db.scalar(
                select(Execution).where(
                    Execution.vm_id == target_vm_id,
                    Execution.idempotency_key == normalized_key,
                )
            )
            if raced is not None:
                if raced.request_payload_hash != payload_hash:
                    raise AppError(
                        code="IDEMPOTENCY_CONFLICT",
                        message=(
                            "Idempotency-Key was already used with different execution parameters"
                        ),
                        status_code=status.HTTP_409_CONFLICT,
                    ) from exc
                return ExecutionAcceptedResponse(
                    id=raced.id,
                    vm_id=raced.vm_id,
                    status=raced.status,
                    status_url=f"{settings.api_prefix.rstrip('/')}/executions/{raced.id}",
                    created_at=raced.created_at,
                    runtime_mode=runtime.runtime_name,
                    is_simulated=runtime.is_simulated,
                )
        raise

    await record_audit_event(
        db,
        action="execution.submitted",
        resource_type="execution",
        user_id=current_user.id,
        resource_id=execution.id,
        details={
            "vm_id": str(vm.id),
            "timeout_seconds": payload.timeout_seconds,
            "command_bytes": command_bytes,
            "runtime_mode": runtime.runtime_name,
        },
        source_ip=source_ip,
    )
    await db.commit()
    await db.refresh(execution)

    task = asyncio.create_task(
        run_execution_async(
            session_factory,
            runtime,
            execution_id=execution.id,
            vm_id=vm.id,
            host_vm_id=vm.host_vm_id,
            command=payload.command,
            timeout_seconds=payload.timeout_seconds,
            max_output_bytes=settings.max_execution_output_bytes,
            request_id=request_id,
        )
    )
    if background_tasks is not None:
        background_tasks.add(task)
        task.add_done_callback(background_tasks.discard)

    return ExecutionAcceptedResponse(
        id=execution.id,
        vm_id=execution.vm_id,
        status=execution.status,
        status_url=f"{settings.api_prefix.rstrip('/')}/executions/{execution.id}",
        created_at=execution.created_at,
        runtime_mode=runtime.runtime_name,
        is_simulated=runtime.is_simulated,
    )


async def _load_owned_execution(
    db: AsyncSession,
    *,
    execution_id: UUID,
    current_user: User,
    source_ip: str | None,
) -> Execution:
    stmt = select(Execution).options(selectinload(Execution.vm)).where(Execution.id == execution_id)
    execution = await db.scalar(stmt)
    if execution is None:
        raise AppError(code="EXECUTION_NOT_FOUND", message="Execution not found", status_code=404)

    try:
        assert_resource_owner(execution.user_id, current_user)
    except AppError:
        await record_audit_event(
            db,
            action="execution.access_denied",
            resource_type="execution",
            user_id=current_user.id,
            resource_id=execution.id,
            source_ip=source_ip,
            commit=True,
        )
        raise

    return execution


async def get_execution_detail(
    db: AsyncSession,
    runtime: VMRuntimeAdapter,
    *,
    execution_id: UUID,
    current_user: User,
    source_ip: str | None,
) -> ExecutionDetailResponse:
    """Fetch execution result after verifying ownership."""
    execution = await _load_owned_execution(
        db, execution_id=execution_id, current_user=current_user, source_ip=source_ip
    )
    return _to_detail_response(execution, runtime)


async def list_vm_executions(
    db: AsyncSession,
    runtime: VMRuntimeAdapter,
    *,
    vm_id: UUID,
    current_user: User,
    source_ip: str | None,
    limit: int = 50,
) -> list[ExecutionDetailResponse]:
    """List recent executions for an owned VM."""
    vm = await db.get(Vm, vm_id)
    if vm is None:
        raise AppError(code="VM_NOT_FOUND", message="VM not found", status_code=404)
    try:
        assert_resource_owner(vm.user_id, current_user)
    except AppError:
        await record_audit_event(
            db,
            action="execution.access_denied",
            resource_type="vm",
            user_id=current_user.id,
            resource_id=vm.id,
            source_ip=source_ip,
            commit=True,
        )
        raise

    stmt = (
        select(Execution)
        .where(Execution.vm_id == vm_id)
        .order_by(Execution.created_at.desc())
        .limit(limit)
    )
    rows = (await db.scalars(stmt)).all()
    return [_to_detail_response(row, runtime) for row in rows]


async def cancel_execution_request(
    db: AsyncSession,
    runtime: VMRuntimeAdapter,
    *,
    execution_id: UUID,
    current_user: User,
    request_id: str,
    source_ip: str | None,
) -> ExecutionDetailResponse:
    """Cancel a queued or running execution and return its updated state."""
    execution = await _load_owned_execution(
        db, execution_id=execution_id, current_user=current_user, source_ip=source_ip
    )
    if execution.status in ("succeeded", "failed", "timed_out", "cancelled"):
        return _to_detail_response(execution, runtime)

    if execution.status == "running":
        try:
            await runtime.cancel_execution(
                RuntimeCancelRequest(
                    vm_id=execution.vm_id,
                    host_vm_id=execution.vm.host_vm_id,
                    execution_id=execution.id,
                    request_id=request_id,
                )
            )
        except RuntimeOperationError as exc:
            logger.warning(
                "execution_cancel_runtime_error",
                extra={"execution_id": str(execution.id), "error_code": exc.code},
            )

    now = datetime.now(UTC)
    execution.status = "cancelled"
    execution.completed_at = now
    if execution.started_at is not None:
        execution.duration_ms = max(0, int((now - execution.started_at).total_seconds() * 1000))

    await record_audit_event(
        db,
        action="execution.cancelled",
        resource_type="execution",
        user_id=current_user.id,
        resource_id=execution.id,
        source_ip=source_ip,
    )
    EXECUTIONS_TOTAL.labels(status="cancelled", runtime_mode=runtime.runtime_name).inc()
    await db.commit()
    await db.refresh(execution)
    return _to_detail_response(execution, runtime)
