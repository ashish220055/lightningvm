"""Quota calculation and enforcement service."""

from uuid import UUID

from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import AppError
from app.db.models.user import User
from app.db.models.vm import Vm
from app.modules.usage.schemas import QuotaSummaryResponse

ACTIVE_VM_STATUSES: tuple[str, ...] = (
    "queued",
    "provisioning",
    "starting",
    "ready",
    "stopping",
)


async def get_active_vm_count(db: AsyncSession, user_id: UUID) -> int:
    """Count non-terminal VMs currently owned by a user."""
    stmt = select(func.count(Vm.id)).where(
        Vm.user_id == user_id,
        Vm.status.in_(ACTIVE_VM_STATUSES),
    )
    count = await db.scalar(stmt)
    return int(count or 0)


async def get_quota_summary(
    db: AsyncSession,
    user_id: UUID,
    settings: Settings,
) -> QuotaSummaryResponse:
    """Build current quota and usage summary for a user."""
    active_count = await get_active_vm_count(db, user_id)
    return QuotaSummaryResponse(
        active_vm_count=active_count,
        max_concurrent_vms=settings.default_user_max_concurrent_vms,
        min_vm_ttl_seconds=settings.min_vm_ttl_seconds,
        default_vm_ttl_seconds=settings.default_vm_ttl_seconds,
        max_vm_ttl_seconds=settings.max_vm_ttl_seconds,
        max_execution_command_bytes=settings.max_execution_command_bytes,
        max_execution_output_bytes=settings.max_execution_output_bytes,
    )


async def enforce_vm_creation_quota(
    db: AsyncSession,
    user: User,
    *,
    ttl_seconds: int,
    settings: Settings,
) -> None:
    """Verify user status, TTL bounds, and concurrent VM quota before VM creation."""
    if user.status != "active":
        raise AppError(
            code="ACCOUNT_SUSPENDED",
            message="Suspended accounts cannot provision VMs",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    if ttl_seconds < settings.min_vm_ttl_seconds or ttl_seconds > settings.max_vm_ttl_seconds:
        raise AppError(
            code="INVALID_VM_TTL",
            message=(
                f"ttl_seconds must be between {settings.min_vm_ttl_seconds} "
                f"and {settings.max_vm_ttl_seconds}"
            ),
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    active_count = await get_active_vm_count(db, user.id)
    if active_count >= settings.default_user_max_concurrent_vms:
        raise AppError(
            code="VM_QUOTA_EXCEEDED",
            message=(f"Concurrent VM limit ({settings.default_user_max_concurrent_vms}) reached"),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
