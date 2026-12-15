"""Background workers for VM TTL expiry, stale host detection, and orphan reconciliation."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.core.config import Settings
from app.db.models.host import Host
from app.db.models.pool import PrewarmedVm
from app.db.models.vm import Vm, VmProfile
from app.integrations.vm_runtime import RuntimeOperationError, RuntimeStopRequest, VMRuntimeAdapter
from app.modules.audit.service import record_audit_event
from app.modules.metrics.service import (
    DEPENDENCY_HEALTHY,
    HOST_MEMORY_MB_RESERVED,
    HOST_MEMORY_MB_TOTAL,
    HOST_VCPU_RESERVED,
    HOST_VCPU_TOTAL,
    HOSTS_COUNT,
    VM_EXPIRATIONS_TOTAL,
    VM_RECONCILIATIONS_TOTAL,
)
from app.modules.scheduler.service import release_vm_capacity
from app.modules.vms.state_machine import transition_vm_state
from app.websocket.pubsub import publish_vm_event

logger = logging.getLogger(__name__)


async def expire_due_vms_once(
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    *,
    batch_limit: int = 50,
    redis: Redis | None = None,
) -> int:
    """Expire ready VMs past expires_at, stop runtime resources, and release capacity."""
    now = datetime.now(UTC)
    async with session_factory() as db:
        due_ids = list(
            (
                await db.scalars(
                    select(Vm.id)
                    .where(Vm.status == "ready", Vm.expires_at <= now)
                    .order_by(Vm.expires_at.asc())
                    .limit(batch_limit)
                )
            ).all()
        )

    expired_count = 0
    for vm_id in due_ids:
        host_vm_id: str | None = None
        async with session_factory() as db:
            vm = await db.scalar(
                select(Vm)
                .where(Vm.id == vm_id, Vm.status == "ready", Vm.expires_at <= datetime.now(UTC))
                .with_for_update()
            )
            if vm is None:
                continue
            host_vm_id = vm.host_vm_id
            await transition_vm_state(
                db,
                vm,
                "expired",
                details={"reason": "ttl_expired"},
            )
            await record_audit_event(
                db,
                action="vm.expired",
                resource_type="vm",
                user_id=vm.user_id,
                resource_id=vm.id,
            )
            expired_user_id = vm.user_id
            await db.commit()
            await publish_vm_event(
                redis,
                user_id=expired_user_id,
                vm_id=vm_id,
                status="expired",
                from_status="ready",
                event_type="vm.expired",
                runtime_mode=runtime.runtime_name,
                is_simulated=runtime.is_simulated,
            )

        cleaned_up = True
        try:
            stop_res = await runtime.stop_vm(
                RuntimeStopRequest(
                    vm_id=vm_id,
                    host_vm_id=host_vm_id,
                    request_id=f"expiry-{vm_id}",
                )
            )
            cleaned_up = stop_res.cleaned_up
        except RuntimeOperationError as exc:
            logger.warning(
                "expiry_stop_failed",
                extra={"vm_id": str(vm_id), "error_code": exc.code},
            )
            cleaned_up = False

        if cleaned_up:
            async with session_factory() as db:
                vm = await db.get(Vm, vm_id)
                if vm is not None and vm.status == "expired":
                    await transition_vm_state(
                        db,
                        vm,
                        "stopped",
                        event_type="vm.expired_stopped",
                        details={"cleaned_up": True},
                    )
                    await release_vm_capacity(db, vm_id=vm.id)
                    stopped_user_id = vm.user_id
                    await db.commit()
                    await publish_vm_event(
                        redis,
                        user_id=stopped_user_id,
                        vm_id=vm.id,
                        status="stopped",
                        from_status="expired",
                        event_type="vm.expired_stopped",
                        runtime_mode=runtime.runtime_name,
                        is_simulated=runtime.is_simulated,
                    )
                    VM_EXPIRATIONS_TOTAL.inc()
                    expired_count += 1

    return expired_count


async def reconcile_cluster_once(
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    settings: Settings,
    *,
    orphan_grace_seconds: float = 10.0,
    redis: Redis | None = None,
) -> dict[str, int]:
    """Detect stale hosts, orphaned/stuck VMs, and host reservation drift."""
    now = datetime.now(UTC)
    heartbeat_cutoff = now - timedelta(seconds=settings.host_heartbeat_timeout_seconds)
    provisioning_cutoff = now - timedelta(seconds=settings.provisioning_timeout_seconds)
    orphan_cutoff = now - timedelta(seconds=orphan_grace_seconds)

    stale_hosts_marked = 0
    orphaned_vms_cleaned = 0
    drifted_hosts_repaired = 0

    # 1. Mark stale online hosts offline
    async with session_factory() as db:
        stale_hosts = list(
            (
                await db.scalars(
                    select(Host).where(
                        Host.status == "online",
                        (Host.last_heartbeat_at.is_(None))
                        | (Host.last_heartbeat_at < heartbeat_cutoff),
                    )
                )
            ).all()
        )
        for host in stale_hosts:
            host.status = "offline"
            await record_audit_event(
                db,
                action="host.marked_offline_stale",
                resource_type="host",
                resource_id=host.id,
                details={"name": host.name},
            )
            stale_hosts_marked += 1
        if stale_hosts:
            await db.commit()

    # 2. Detect stuck / orphaned VMs
    async with session_factory() as db:
        candidates = list(
            (
                await db.scalars(
                    select(Vm)
                    .options(selectinload(Vm.host))
                    .where(
                        Vm.status.in_(
                            ("queued", "provisioning", "starting", "ready", "stopping", "failed")
                        )
                    )
                )
            ).all()
        )

    for vm_row in candidates:
        reason: str | None = None
        if vm_row.status == "failed":
            reason = "failed_cleanup"
        elif vm_row.status == "stopping" and vm_row.updated_at <= orphan_cutoff:
            reason = "stuck_stopping"
        elif (
            vm_row.status in ("queued", "provisioning", "starting")
            and vm_row.requested_at <= provisioning_cutoff
        ):
            reason = "provisioning_timeout"
        elif vm_row.status == "ready" and vm_row.updated_at <= orphan_cutoff:
            if vm_row.host is not None and vm_row.host.status == "offline":
                reason = "host_offline"
            elif vm_row.host_vm_id is not None and runtime.is_simulated:
                live_status = await runtime.get_vm_status(vm_row.host_vm_id)
                if live_status is None:
                    reason = "missing_from_runtime"

        if reason is None:
            continue

        cleaned = await _cleanup_orphaned_vm(
            session_factory,
            runtime,
            vm_id=vm_row.id,
            reason=reason,
            redis=redis,
        )
        if cleaned:
            VM_RECONCILIATIONS_TOTAL.labels(reason=reason).inc()
            orphaned_vms_cleaned += 1

    # 3. Repair any host reservation drift against active capacity_reserved=true VMs & pool slots
    async with session_factory() as db:
        hosts = list((await db.scalars(select(Host).with_for_update())).all())
        for host in hosts:
            vm_row_sum = (
                await db.execute(
                    select(
                        func.coalesce(func.sum(VmProfile.vcpu), 0),
                        func.coalesce(func.sum(VmProfile.memory_mb), 0),
                    )
                    .select_from(Vm)
                    .join(VmProfile, Vm.profile_id == VmProfile.id)
                    .where(Vm.host_id == host.id, Vm.capacity_reserved.is_(True))
                )
            ).one()
            pool_row_sum = (
                await db.execute(
                    select(
                        func.coalesce(func.sum(VmProfile.vcpu), 0),
                        func.coalesce(func.sum(VmProfile.memory_mb), 0),
                    )
                    .select_from(PrewarmedVm)
                    .join(VmProfile, PrewarmedVm.profile_id == VmProfile.id)
                    .where(PrewarmedVm.host_id == host.id, PrewarmedVm.capacity_reserved.is_(True))
                )
            ).one()
            expected_vcpu = int(vm_row_sum[0] or 0) + int(pool_row_sum[0] or 0)
            expected_mem = int(vm_row_sum[1] or 0) + int(pool_row_sum[1] or 0)
            if host.reserved_vcpu != expected_vcpu or host.reserved_memory_mb != expected_mem:
                host.reserved_vcpu = expected_vcpu
                host.reserved_memory_mb = expected_mem
                drifted_hosts_repaired += 1
                VM_RECONCILIATIONS_TOTAL.labels(reason="capacity_drift").inc()
        if drifted_hosts_repaired:
            await db.commit()

        online_hosts = [h for h in hosts if h.status == "online"]
        offline_hosts = [h for h in hosts if h.status != "online"]
        HOSTS_COUNT.labels(status="online").set(len(online_hosts))
        HOSTS_COUNT.labels(status="offline").set(len(offline_hosts))
        HOST_VCPU_TOTAL.set(sum(h.total_vcpu for h in online_hosts))
        HOST_VCPU_RESERVED.set(sum(h.reserved_vcpu for h in hosts))
        HOST_MEMORY_MB_TOTAL.set(sum(h.total_memory_mb for h in online_hosts))
        HOST_MEMORY_MB_RESERVED.set(sum(h.reserved_memory_mb for h in hosts))
        DEPENDENCY_HEALTHY.labels(dependency="postgres").set(1)
        if redis is not None:
            try:
                await redis.ping()
                DEPENDENCY_HEALTHY.labels(dependency="redis").set(1)
            except Exception:
                DEPENDENCY_HEALTHY.labels(dependency="redis").set(0)

    return {
        "stale_hosts_marked": stale_hosts_marked,
        "orphaned_vms_cleaned": orphaned_vms_cleaned,
        "drifted_hosts_repaired": drifted_hosts_repaired,
    }


async def _cleanup_orphaned_vm(
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    *,
    vm_id: UUID,
    reason: str,
    redis: Redis | None = None,
) -> bool:
    async with session_factory() as db:
        vm = await db.get(Vm, vm_id)
        if vm is None or vm.status == "stopped":
            return False
        host_vm_id = vm.host_vm_id

    try:
        stop_res = await runtime.stop_vm(
            RuntimeStopRequest(
                vm_id=vm_id,
                host_vm_id=host_vm_id,
                request_id=f"reconcile-{vm_id}",
            )
        )
        if not stop_res.cleaned_up:
            return False
    except RuntimeOperationError:
        return False

    async with session_factory() as db:
        vm = await db.get(Vm, vm_id)
        if vm is None or vm.status == "stopped":
            return False
        previous_status = vm.status
        if vm.status not in ("stopping", "failed", "expired"):
            await transition_vm_state(
                db,
                vm,
                "failed",
                failure_code=f"RECONCILED_{reason.upper()}",
                failure_message=f"VM reconciled by background worker ({reason})",
                details={"reason": reason},
            )
            previous_status = "failed"
        await transition_vm_state(
            db,
            vm,
            "stopped",
            event_type="vm.reconciled_stopped",
            details={"reason": reason},
        )
        await release_vm_capacity(db, vm_id=vm.id)
        await record_audit_event(
            db,
            action="vm.reconciled",
            resource_type="vm",
            user_id=vm.user_id,
            resource_id=vm.id,
            details={"reason": reason},
        )
        reconciled_user_id = vm.user_id
        await db.commit()
        await publish_vm_event(
            redis,
            user_id=reconciled_user_id,
            vm_id=vm.id,
            status="stopped",
            from_status=previous_status,
            event_type="vm.reconciled_stopped",
            runtime_mode=runtime.runtime_name,
            is_simulated=runtime.is_simulated,
        )
    return True


async def run_expiry_loop(
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    interval_seconds: float,
    *,
    redis: Redis | None = None,
) -> None:
    """Periodically expire VMs whose TTL has elapsed."""
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await expire_due_vms_once(session_factory, runtime, redis=redis)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("expiry_worker_error", extra={"error_type": type(exc).__name__})


async def run_reconciliation_loop(
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    settings: Settings,
    interval_seconds: float,
    *,
    redis: Redis | None = None,
) -> None:
    """Periodically check stale hosts, orphaned VMs, and reservation drift."""
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await reconcile_cluster_once(session_factory, runtime, settings, redis=redis)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("reconciliation_worker_error", extra={"error_type": type(exc).__name__})
