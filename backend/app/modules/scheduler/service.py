"""Deterministic least-loaded host scheduler with atomic capacity reservation and release."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import status
from sqlalchemy import Float, cast, func, select, update
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import AppError
from app.db.models.host import Host
from app.db.models.vm import Vm, VmProfile
from app.modules.metrics.service import SCHEDULER_PLACEMENTS_TOTAL


async def _ensure_mock_host_if_empty(db: AsyncSession) -> None:
    """Bootstrap a simulated local host only when running MockRuntime with zero hosts."""
    host_count = await db.scalar(select(func.count(Host.id)))
    if (host_count or 0) > 0:
        return

    now = datetime.now(UTC)
    stmt = (
        postgresql.insert(Host)
        .values(
            name="mock-host-local",
            agent_identity="mock-agent-local",
            status="online",
            total_vcpu=16,
            total_memory_mb=16384,
            reserved_vcpu=0,
            reserved_memory_mb=0,
            firecracker_version="mock-runtime",
            kernel_version="simulated",
            last_heartbeat_at=now,
        )
        .on_conflict_do_nothing(index_elements=["agent_identity"])
    )
    await db.execute(stmt)


async def reserve_least_loaded_host(
    db: AsyncSession,
    *,
    vcpu: int,
    memory_mb: int,
    settings: Settings,
    is_simulated_runtime: bool,
) -> Host:
    """Select the least-loaded eligible online host and reserve CPU/memory atomically."""
    if is_simulated_runtime:
        await _ensure_mock_host_if_empty(db)

    now = datetime.now(UTC)
    fresh_cutoff = now - timedelta(seconds=settings.host_heartbeat_timeout_seconds)

    utilization = (cast(Host.reserved_vcpu, Float) / Host.total_vcpu) + (
        cast(Host.reserved_memory_mb, Float) / Host.total_memory_mb
    )
    stmt = (
        select(Host)
        .where(
            Host.status == "online",
            Host.last_heartbeat_at.is_not(None),
            Host.last_heartbeat_at >= fresh_cutoff,
            (Host.total_vcpu - Host.reserved_vcpu) >= vcpu,
            (Host.total_memory_mb - Host.reserved_memory_mb) >= memory_mb,
        )
        .order_by(utilization.asc(), Host.reserved_vcpu.asc(), Host.id.asc())
        .with_for_update()
        .limit(1)
    )
    host = await db.scalar(stmt)

    if host is None:
        SCHEDULER_PLACEMENTS_TOTAL.labels(outcome="no_capacity").inc()
        raise AppError(
            code="NO_CAPACITY_AVAILABLE",
            message="No healthy compute host has sufficient available capacity",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    if host.reserved_vcpu + vcpu > host.total_vcpu or (
        host.reserved_memory_mb + memory_mb > host.total_memory_mb
    ):
        SCHEDULER_PLACEMENTS_TOTAL.labels(outcome="no_capacity").inc()
        raise AppError(
            code="NO_CAPACITY_AVAILABLE",
            message="Selected host capacity changed concurrently",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    host.reserved_vcpu += vcpu
    host.reserved_memory_mb += memory_mb
    SCHEDULER_PLACEMENTS_TOTAL.labels(outcome="reserved").inc()
    return host


async def reserve_host_for_vm(
    db: AsyncSession,
    *,
    vm: Vm,
    vcpu: int,
    memory_mb: int,
    settings: Settings,
    is_simulated_runtime: bool,
) -> Host:
    """Select the least-loaded eligible online host and reserve CPU/memory for a VM."""
    host = await reserve_least_loaded_host(
        db,
        vcpu=vcpu,
        memory_mb=memory_mb,
        settings=settings,
        is_simulated_runtime=is_simulated_runtime,
    )
    vm.host_id = host.id
    vm.capacity_reserved = True
    return host


async def decrement_host_capacity(
    db: AsyncSession,
    *,
    host_id: UUID | None,
    profile_id: UUID | None,
) -> None:
    """Safely decrement reserved host CPU/memory for a given profile."""
    if host_id is None or profile_id is None:
        return
    profile = await db.get(VmProfile, profile_id)
    if profile is None:
        return
    await db.execute(
        update(Host)
        .where(Host.id == host_id)
        .values(
            reserved_vcpu=func.greatest(0, Host.reserved_vcpu - profile.vcpu),
            reserved_memory_mb=func.greatest(0, Host.reserved_memory_mb - profile.memory_mb),
        )
    )


async def release_vm_capacity(db: AsyncSession, *, vm_id: UUID) -> bool:
    """Atomically and idempotently release a VM's reserved host CPU/memory exactly once."""
    released = (
        await db.execute(
            update(Vm)
            .where(Vm.id == vm_id, Vm.capacity_reserved.is_(True))
            .values(capacity_reserved=False)
            .returning(Vm.host_id, Vm.profile_id)
        )
    ).first()

    if released is None:
        return False

    host_id, profile_id = released
    await decrement_host_capacity(db, host_id=host_id, profile_id=profile_id)
    return True
