"""Quota calculation and enforcement service."""

from uuid import UUID

from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import AppError
from app.db.models.execution import Execution
from app.db.models.host import Host
from app.db.models.user import User
from app.db.models.vm import Vm
from app.integrations.vm_runtime import VMRuntimeAdapter
from app.modules.usage.schemas import DashboardSummaryResponse, QuotaSummaryResponse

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


def _percentile(sorted_values: list[float], pct: float) -> float | None:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return round(sorted_values[0], 2)
    rank = (len(sorted_values) - 1) * pct
    low = int(rank)
    high = min(low + 1, len(sorted_values) - 1)
    frac = rank - low
    return round(sorted_values[low] * (1 - frac) + sorted_values[high] * frac, 2)


async def get_dashboard_summary(
    db: AsyncSession,
    *,
    user_id: UUID,
    runtime: VMRuntimeAdapter,
) -> DashboardSummaryResponse:
    """Compute aggregate VM, execution, and provisioning latency metrics for a user."""
    active_vm_count = await get_active_vm_count(db, user_id)
    total_vm_count = int(
        await db.scalar(select(func.count(Vm.id)).where(Vm.user_id == user_id)) or 0
    )

    total_exec = int(
        await db.scalar(select(func.count(Execution.id)).where(Execution.user_id == user_id)) or 0
    )
    succeeded_exec = int(
        await db.scalar(
            select(func.count(Execution.id)).where(
                Execution.user_id == user_id, Execution.status == "succeeded"
            )
        )
        or 0
    )
    failed_exec = int(
        await db.scalar(
            select(func.count(Execution.id)).where(
                Execution.user_id == user_id,
                Execution.status.in_(("failed", "timed_out")),
            )
        )
        or 0
    )

    latency_rows = (
        await db.execute(
            select(Vm.requested_at, Vm.ready_at).where(
                Vm.user_id == user_id,
                Vm.ready_at.is_not(None),
            )
        )
    ).all()
    latencies_ms = sorted(
        max(0.0, (ready_at - requested_at).total_seconds() * 1000.0)
        for requested_at, ready_at in latency_rows
        if ready_at is not None
    )

    if runtime.is_simulated:
        compute_hosts_online = 1
        compute_hosts_total = 1
    else:
        compute_hosts_total = int(await db.scalar(select(func.count(Host.id))) or 0)
        compute_hosts_online = int(
            await db.scalar(select(func.count(Host.id)).where(Host.status == "online")) or 0
        )

    return DashboardSummaryResponse(
        active_vm_count=active_vm_count,
        total_vm_count=total_vm_count,
        total_execution_count=total_exec,
        succeeded_execution_count=succeeded_exec,
        failed_execution_count=failed_exec,
        provisioning_latency_p50_ms=_percentile(latencies_ms, 0.50),
        provisioning_latency_p95_ms=_percentile(latencies_ms, 0.95),
        provisioning_sample_count=len(latencies_ms),
        runtime_mode=runtime.runtime_name,
        is_simulated=runtime.is_simulated,
        compute_hosts_online=compute_hosts_online,
        compute_hosts_total=compute_hosts_total,
    )
