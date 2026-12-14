"""Service logic for host registration, heartbeats, and startup reconciliation."""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import AppError
from app.db.models.host import Host, HostHeartbeat
from app.db.models.vm import Vm
from app.modules.audit.service import record_audit_event
from app.modules.hosts.schemas import (
    HostHeartbeatRequest,
    HostHeartbeatResponse,
    HostReconcileRequest,
    HostReconcileResponse,
    HostRegisterRequest,
    HostRegisterResponse,
)
from app.modules.vms.state_machine import transition_vm_state

NON_TERMINAL_VM_STATUSES = ("queued", "provisioning", "starting", "ready", "stopping")


async def register_host(
    db: AsyncSession,
    payload: HostRegisterRequest,
    *,
    source_ip: str | None,
) -> HostRegisterResponse:
    """Register a compute host or update its metadata when its agent restarts."""
    now = datetime.now(UTC)
    host = await db.scalar(select(Host).where(Host.agent_identity == payload.agent_identity))
    if host is None:
        host = await db.scalar(select(Host).where(Host.name == payload.name))

    if host is None:
        host = Host(
            name=payload.name,
            agent_identity=payload.agent_identity,
            status="online",
            total_vcpu=payload.total_vcpu,
            total_memory_mb=payload.total_memory_mb,
            firecracker_version=payload.firecracker_version,
            kernel_version=payload.kernel_version,
            last_heartbeat_at=now,
        )
        db.add(host)
        await db.flush()
    else:
        host.name = payload.name
        host.agent_identity = payload.agent_identity
        host.status = "online"
        host.total_vcpu = payload.total_vcpu
        host.total_memory_mb = payload.total_memory_mb
        host.firecracker_version = payload.firecracker_version
        host.kernel_version = payload.kernel_version
        host.last_heartbeat_at = now

    await record_audit_event(
        db,
        action="host.registered",
        resource_type="host",
        resource_id=host.id,
        details={
            "name": host.name,
            "agent_identity": host.agent_identity,
            "firecracker_version": host.firecracker_version,
        },
        source_ip=source_ip,
    )
    await db.commit()
    await db.refresh(host)

    return HostRegisterResponse(
        host_id=host.id,
        name=host.name,
        agent_identity=host.agent_identity,
        status=host.status,
        heartbeat_interval_seconds=10,
    )


async def record_host_heartbeat(
    db: AsyncSession,
    host_id: UUID,
    payload: HostHeartbeatRequest,
) -> HostHeartbeatResponse:
    """Update host last_heartbeat_at and append a host_heartbeats sample."""
    host = await db.get(Host, host_id)
    if host is None:
        raise AppError(
            code="HOST_NOT_FOUND",
            message="Compute host not found",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    now = datetime.now(UTC)
    host.last_heartbeat_at = now
    if host.status == "offline":
        host.status = "online"

    sample = HostHeartbeat(
        host_id=host.id,
        available_vcpu=payload.available_vcpu,
        available_memory_mb=payload.available_memory_mb,
        running_vm_count=payload.running_vm_count,
        reported_at=now,
    )
    db.add(sample)
    await db.commit()

    return HostHeartbeatResponse(host_id=host.id, recorded_at=now)


async def reconcile_host_vms(
    db: AsyncSession,
    host_id: UUID,
    payload: HostReconcileRequest,
    *,
    source_ip: str | None,
) -> HostReconcileResponse:
    """Mark non-terminal VMs missing from the Host Agent as failed/stopped."""
    host = await db.get(Host, host_id)
    if host is None:
        raise AppError(
            code="HOST_NOT_FOUND",
            message="Compute host not found",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    active_ids = set(payload.active_host_vm_ids)
    stmt = (
        select(Vm)
        .options(selectinload(Vm.profile))
        .where(Vm.host_id == host.id, Vm.status.in_(NON_TERMINAL_VM_STATUSES))
    )
    vms = list((await db.scalars(stmt)).all())

    reconciled_ids: list[UUID] = []
    for vm in vms:
        if vm.host_vm_id is not None and vm.host_vm_id in active_ids:
            continue

        if vm.status != "failed":
            await transition_vm_state(
                db,
                vm,
                "failed",
                failure_code="HOST_VM_MISSING_ON_RECONCILE",
                failure_message="VM process was absent during Host Agent startup reconciliation",
                details={"host_id": str(host.id)},
            )
        await transition_vm_state(
            db,
            vm,
            "stopped",
            event_type="vm.reconciled_stopped",
            details={"host_id": str(host.id)},
        )
        host.reserved_vcpu = max(0, host.reserved_vcpu - vm.profile.vcpu)
        host.reserved_memory_mb = max(0, host.reserved_memory_mb - vm.profile.memory_mb)
        reconciled_ids.append(vm.id)

    if reconciled_ids:
        await record_audit_event(
            db,
            action="host.reconciled_missing_vms",
            resource_type="host",
            resource_id=host.id,
            details={"reconciled_count": len(reconciled_ids)},
            source_ip=source_ip,
        )

    await db.commit()
    return HostReconcileResponse(host_id=host.id, reconciled_missing_vm_ids=reconciled_ids)
