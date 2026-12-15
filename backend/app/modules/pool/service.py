"""Prewarmed microVM pool manager: warming, atomic checkout, and replenishment."""

import asyncio
import contextlib
import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.exceptions import AppError
from app.db.models.host import Host
from app.db.models.pool import PrewarmedVm
from app.db.models.vm import Vm
from app.integrations.vm_runtime import (
    RuntimeCreateRequest,
    RuntimeOperationError,
    RuntimeStopRequest,
    VMRuntimeAdapter,
)
from app.modules.metrics.service import VM_POOL_CHECKOUTS_TOTAL, VM_POOL_READY_VMS
from app.modules.scheduler.service import decrement_host_capacity, reserve_least_loaded_host
from app.modules.vm_images.service import resolve_enabled_image
from app.modules.vm_profiles.service import resolve_enabled_profile

logger = logging.getLogger(__name__)


async def release_prewarmed_slot_capacity(db: AsyncSession, *, slot_id: UUID) -> bool:
    """Atomically release capacity held by a prewarmed pool slot once."""
    released = (
        await db.execute(
            update(PrewarmedVm)
            .where(PrewarmedVm.id == slot_id, PrewarmedVm.capacity_reserved.is_(True))
            .values(capacity_reserved=False)
            .returning(PrewarmedVm.host_id, PrewarmedVm.profile_id)
        )
    ).first()
    if released is None:
        return False
    host_id, profile_id = released
    await decrement_host_capacity(db, host_id=host_id, profile_id=profile_id)
    return True


async def _refresh_ready_gauge(db: AsyncSession) -> int:
    count = int(
        await db.scalar(select(func.count(PrewarmedVm.id)).where(PrewarmedVm.status == "ready"))
        or 0
    )
    VM_POOL_READY_VMS.set(count)
    return count


async def warm_pool_slot(
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    settings: Settings,
    *,
    profile_name: str | None = None,
    image_name: str | None = None,
) -> PrewarmedVm | None:
    """Provision and boot one prewarmed microVM into the ready pool."""
    target_profile = profile_name or settings.prewarmed_pool_profile
    target_image = image_name or settings.prewarmed_pool_image
    slot_id = uuid4()

    async with session_factory() as db:
        try:
            profile = await resolve_enabled_profile(db, target_profile)
            image = await resolve_enabled_image(db, target_image)
            host = await reserve_least_loaded_host(
                db,
                vcpu=profile.vcpu,
                memory_mb=profile.memory_mb,
                settings=settings,
                is_simulated_runtime=runtime.is_simulated,
            )
        except AppError as exc:
            logger.info("prewarm_slot_skipped", extra={"code": exc.code})
            return None

        slot = PrewarmedVm(
            id=slot_id,
            profile_id=profile.id,
            image_id=image.id,
            host_id=host.id,
            status="warming",
            capacity_reserved=True,
        )
        db.add(slot)
        await db.commit()

        runtime_req = RuntimeCreateRequest(
            vm_id=slot_id,
            profile_name=profile.name,
            vcpu=profile.vcpu,
            memory_mb=profile.memory_mb,
            disk_mb=profile.disk_mb,
            image_name=image.name,
            image_version=image.version,
            kernel_digest=image.kernel_digest,
            rootfs_digest=image.rootfs_digest,
            request_id=f"pool-{slot_id}",
        )

    host_vm_id: str | None = None
    try:
        result = await runtime.create_vm(runtime_req)
        host_vm_id = result.host_vm_id
    except RuntimeOperationError as exc:
        if not exc.cleanup_completed:
            with contextlib.suppress(RuntimeOperationError):
                await runtime.stop_vm(
                    RuntimeStopRequest(
                        vm_id=slot_id,
                        host_vm_id=None,
                        request_id=f"pool-cleanup-{slot_id}",
                    )
                )
        async with session_factory() as db:
            db_slot = await db.get(PrewarmedVm, slot_id)
            if db_slot is not None:
                db_slot.status = "retired"
                db_slot.retired_at = datetime.now(UTC)
            await release_prewarmed_slot_capacity(db, slot_id=slot_id)
            await db.commit()
            await _refresh_ready_gauge(db)
        return None
    except Exception as exc:
        logger.warning("prewarm_slot_unexpected_error", extra={"error_type": type(exc).__name__})
        async with session_factory() as db:
            db_slot = await db.get(PrewarmedVm, slot_id)
            if db_slot is not None:
                db_slot.status = "retired"
                db_slot.retired_at = datetime.now(UTC)
            await release_prewarmed_slot_capacity(db, slot_id=slot_id)
            await db.commit()
            await _refresh_ready_gauge(db)
        return None

    async with session_factory() as db:
        db_slot = await db.get(PrewarmedVm, slot_id)
        if db_slot is None or db_slot.status != "warming":
            with contextlib.suppress(RuntimeOperationError):
                await runtime.stop_vm(
                    RuntimeStopRequest(
                        vm_id=slot_id,
                        host_vm_id=host_vm_id,
                        request_id=f"pool-cleanup-{slot_id}",
                    )
                )
            await release_prewarmed_slot_capacity(db, slot_id=slot_id)
            await db.commit()
            return None

        db_slot.host_vm_id = host_vm_id
        db_slot.status = "ready"
        db_slot.ready_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(db_slot)
        await _refresh_ready_gauge(db)
        return db_slot


async def claim_ready_pool_slot(
    db: AsyncSession,
    *,
    profile_id: UUID,
    image_id: UUID,
    vm: Vm,
    settings: Settings,
) -> PrewarmedVm | None:
    """Atomically claim one ready prewarmed VM and transfer host reservation to Vm."""
    now = datetime.now(UTC)
    fresh_cutoff = now - timedelta(seconds=settings.host_heartbeat_timeout_seconds)

    stmt = (
        select(PrewarmedVm)
        .join(Host, PrewarmedVm.host_id == Host.id)
        .where(
            PrewarmedVm.profile_id == profile_id,
            PrewarmedVm.image_id == image_id,
            PrewarmedVm.status == "ready",
            PrewarmedVm.capacity_reserved.is_(True),
            PrewarmedVm.host_vm_id.is_not(None),
            Host.status == "online",
            Host.last_heartbeat_at.is_not(None),
            Host.last_heartbeat_at >= fresh_cutoff,
        )
        .order_by(PrewarmedVm.ready_at.asc(), PrewarmedVm.id.asc())
        .with_for_update(of=PrewarmedVm, skip_locked=True)
        .limit(1)
    )
    slot = await db.scalar(stmt)
    if slot is None:
        VM_POOL_CHECKOUTS_TOTAL.labels(outcome="miss").inc()
        return None

    slot.status = "claimed"
    slot.capacity_reserved = False
    slot.claimed_vm_id = vm.id
    slot.claimed_at = now

    vm.host_id = slot.host_id
    vm.host_vm_id = slot.host_vm_id
    vm.capacity_reserved = True

    VM_POOL_CHECKOUTS_TOTAL.labels(outcome="hit").inc()
    return slot


async def replenish_pool_once(
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    settings: Settings,
) -> int:
    """Retire unhealthy ready slots and replenish pool up to configured target size."""
    now = datetime.now(UTC)
    fresh_cutoff = now - timedelta(seconds=settings.host_heartbeat_timeout_seconds)

    # Retire stale/offline-host slots or leaked retired capacity slots first
    async with session_factory() as db:
        stale_slots = list(
            (
                await db.scalars(
                    select(PrewarmedVm)
                    .join(Host, PrewarmedVm.host_id == Host.id)
                    .where(
                        (
                            (PrewarmedVm.status == "ready")
                            & (
                                (Host.status != "online")
                                | (Host.last_heartbeat_at.is_(None))
                                | (Host.last_heartbeat_at < fresh_cutoff)
                            )
                        )
                        | (
                            (PrewarmedVm.status == "retired")
                            & (PrewarmedVm.capacity_reserved.is_(True))
                        )
                    )
                )
            ).all()
        )
        to_stop: list[tuple[UUID, str | None]] = []
        for slot in stale_slots:
            to_stop.append((slot.id, slot.host_vm_id))
            slot.status = "retired"
            slot.retired_at = slot.retired_at or now
            await release_prewarmed_slot_capacity(db, slot_id=slot.id)
        if stale_slots:
            await db.commit()

    for slot_id, host_vm_id in to_stop:
        with contextlib.suppress(RuntimeOperationError):
            await runtime.stop_vm(
                RuntimeStopRequest(
                    vm_id=slot_id,
                    host_vm_id=host_vm_id,
                    request_id=f"pool-retire-{slot_id}",
                )
            )

    if not settings.enable_prewarmed_pool or settings.prewarmed_pool_size <= 0:
        async with session_factory() as db:
            await _refresh_ready_gauge(db)
        return 0

    async with session_factory() as db:
        try:
            profile = await resolve_enabled_profile(db, settings.prewarmed_pool_profile)
            image = await resolve_enabled_image(db, settings.prewarmed_pool_image)
        except AppError:
            return 0
        current_active = int(
            await db.scalar(
                select(func.count(PrewarmedVm.id)).where(
                    PrewarmedVm.profile_id == profile.id,
                    PrewarmedVm.image_id == image.id,
                    PrewarmedVm.status.in_(("warming", "ready")),
                )
            )
            or 0
        )

    needed = max(0, settings.prewarmed_pool_size - current_active)
    warmed = 0
    for _ in range(needed):
        slot = await warm_pool_slot(session_factory, runtime, settings)
        if slot is None:
            break
        warmed += 1

    async with session_factory() as db:
        await _refresh_ready_gauge(db)
    return warmed


async def run_pool_replenisher_loop(
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    settings: Settings,
) -> None:
    """Periodically maintain the configured prewarmed microVM pool."""
    while True:
        try:
            await replenish_pool_once(session_factory, runtime, settings)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("pool_replenisher_error", extra={"error_type": type(exc).__name__})
        await asyncio.sleep(settings.prewarmed_pool_interval_seconds)
