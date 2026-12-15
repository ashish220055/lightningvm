"""VM lifecycle service: creation, idempotency, listing, deletion, and runtime wiring."""

import asyncio
import base64
import json
import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import status
from redis.asyncio import Redis
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.core.config import Settings
from app.core.dependencies import assert_resource_owner
from app.core.exceptions import AppError
from app.db.models.user import User
from app.db.models.vm import Vm, VmEvent, VmImage, VmProfile
from app.integrations.vm_runtime import (
    RuntimeCreateRequest,
    RuntimeOperationError,
    RuntimeStopRequest,
    VMRuntimeAdapter,
)
from app.modules.audit.service import record_audit_event
from app.modules.metrics.service import VM_CREATE_REQUESTS_TOTAL, VM_PROVISIONING_DURATION
from app.modules.pool.service import claim_ready_pool_slot, replenish_pool_once
from app.modules.scheduler.service import release_vm_capacity, reserve_host_for_vm
from app.modules.usage.service import enforce_vm_creation_quota
from app.modules.vm_images.service import resolve_enabled_image
from app.modules.vm_profiles.service import resolve_enabled_profile
from app.modules.vms.schemas import (
    CreateVmRequest,
    VmAcceptedResponse,
    VmDetailResponse,
    VmEventResponse,
    VmListResponse,
)
from app.modules.vms.state_machine import transition_vm_state
from app.websocket.pubsub import publish_vm_event

logger = logging.getLogger(__name__)


def _status_url(api_prefix: str, vm_id: UUID) -> str:
    return f"{api_prefix.rstrip('/')}/vms/{vm_id}"


def _encode_cursor(created_at: datetime, vm_id: UUID) -> str:
    raw = json.dumps({"created_at": created_at.isoformat(), "id": str(vm_id)}).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        decoded = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        payload = json.loads(decoded)
        return datetime.fromisoformat(payload["created_at"]), UUID(payload["id"])
    except Exception as exc:
        raise AppError(
            code="INVALID_CURSOR",
            message="Pagination cursor is invalid",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc


def _to_detail_response(vm: Vm, runtime: VMRuntimeAdapter) -> VmDetailResponse:
    return VmDetailResponse(
        id=vm.id,
        status=vm.status,
        profile=vm.profile.name,
        image=f"{vm.image.name}:{vm.image.version}",
        host_id=vm.host_id,
        host_vm_id=vm.host_vm_id,
        requested_at=vm.requested_at,
        provisioning_started_at=vm.provisioning_started_at,
        ready_at=vm.ready_at,
        stopped_at=vm.stopped_at,
        expires_at=vm.expires_at,
        failure_code=vm.failure_code,
        failure_message=vm.failure_message,
        created_at=vm.created_at,
        updated_at=vm.updated_at,
        runtime_mode=runtime.runtime_name,
        is_simulated=runtime.is_simulated,
    )


def _schedule_background_task(
    background_tasks: set[asyncio.Task[None]] | None,
    coro: object,
) -> None:
    task = asyncio.create_task(coro)  # type: ignore[arg-type]
    if background_tasks is not None:
        background_tasks.add(task)
        task.add_done_callback(background_tasks.discard)


async def provision_vm_async(
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    *,
    vm_id: UUID,
    profile_data: dict[str, object],
    image_data: dict[str, object],
    request_id: str,
    redis: Redis | None = None,
) -> None:
    """Execute asynchronous VM provisioning and persist lifecycle transitions."""

    async def _on_stage(stage: str, host_vm_id: str | None) -> None:
        async with session_factory() as db:
            vm = await db.get(Vm, vm_id)
            if vm is None or vm.status in ("stopping", "stopped", "failed", "expired"):
                return
            prev_status = vm.status
            await transition_vm_state(
                db,
                vm,
                stage,
                host_vm_id=host_vm_id,
                details={
                    "runtime_mode": runtime.runtime_name,
                    "is_simulated": runtime.is_simulated,
                },
            )
            await db.commit()
            await publish_vm_event(
                redis,
                user_id=vm.user_id,
                vm_id=vm.id,
                status=stage,
                from_status=prev_status,
                event_type=f"vm.{stage}",
                runtime_mode=runtime.runtime_name,
                is_simulated=runtime.is_simulated,
            )

    runtime_req = RuntimeCreateRequest(
        vm_id=vm_id,
        profile_name=str(profile_data["name"]),
        vcpu=int(profile_data["vcpu"]),  # type: ignore[arg-type]
        memory_mb=int(profile_data["memory_mb"]),  # type: ignore[arg-type]
        disk_mb=int(profile_data["disk_mb"]),  # type: ignore[arg-type]
        image_name=str(image_data["name"]),
        image_version=str(image_data["version"]),
        kernel_digest=str(image_data["kernel_digest"]),
        rootfs_digest=str(image_data["rootfs_digest"]),
        request_id=request_id,
    )

    try:
        result = await runtime.create_vm(runtime_req, on_stage=_on_stage)
    except RuntimeOperationError as exc:
        await _handle_provisioning_failure(
            session_factory,
            runtime,
            vm_id=vm_id,
            failure_code=exc.code,
            failure_message=exc.message,
            cleanup_completed=exc.cleanup_completed,
            request_id=request_id,
            redis=redis,
        )
        return
    except Exception as exc:
        logger.exception("unexpected_vm_provisioning_error", extra={"vm_id": str(vm_id)})
        await _handle_provisioning_failure(
            session_factory,
            runtime,
            vm_id=vm_id,
            failure_code="PROVISIONING_ERROR",
            failure_message=f"Unexpected runtime failure ({type(exc).__name__})",
            cleanup_completed=False,
            request_id=request_id,
            redis=redis,
        )
        return

    async with session_factory() as db:
        vm = await db.get(Vm, vm_id)
        if vm is None:
            return
        prev_status = vm.status
        await transition_vm_state(
            db,
            vm,
            "ready",
            host_vm_id=result.host_vm_id,
            details={
                "runtime_mode": result.runtime_mode,
                "is_simulated": result.is_simulated,
            },
        )
        await db.commit()
        await publish_vm_event(
            redis,
            user_id=vm.user_id,
            vm_id=vm.id,
            status="ready",
            from_status=prev_status,
            event_type="vm.ready",
            runtime_mode=result.runtime_mode,
            is_simulated=result.is_simulated,
        )
        if vm.ready_at is not None:
            elapsed = (vm.ready_at - vm.requested_at).total_seconds()
            VM_PROVISIONING_DURATION.labels(runtime_mode=result.runtime_mode).observe(
                max(0.0, elapsed)
            )


async def _handle_provisioning_failure(
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    *,
    vm_id: UUID,
    failure_code: str,
    failure_message: str,
    cleanup_completed: bool,
    request_id: str,
    redis: Redis | None = None,
) -> None:
    host_vm_id: str | None = None
    async with session_factory() as db:
        vm = await db.get(Vm, vm_id)
        if vm is None:
            return
        host_vm_id = vm.host_vm_id
        if vm.status not in ("failed", "stopped", "expired"):
            prev_status = vm.status
            await transition_vm_state(
                db,
                vm,
                "failed",
                failure_code=failure_code,
                failure_message=failure_message,
                details={
                    "runtime_mode": runtime.runtime_name,
                    "is_simulated": runtime.is_simulated,
                },
            )
            await db.commit()
            await publish_vm_event(
                redis,
                user_id=vm.user_id,
                vm_id=vm.id,
                status="failed",
                from_status=prev_status,
                event_type="vm.failed",
                runtime_mode=runtime.runtime_name,
                is_simulated=runtime.is_simulated,
            )

    if not cleanup_completed:
        try:
            stop_res = await runtime.stop_vm(
                RuntimeStopRequest(vm_id=vm_id, host_vm_id=host_vm_id, request_id=request_id)
            )
            cleanup_completed = stop_res.cleaned_up
        except RuntimeOperationError:
            cleanup_completed = False

    if cleanup_completed:
        async with session_factory() as db:
            vm = await db.get(Vm, vm_id)
            if vm is not None and vm.status == "failed":
                await transition_vm_state(
                    db,
                    vm,
                    "stopped",
                    event_type="vm.cleanup_completed",
                    details={
                        "reason": "post_failure_cleanup",
                        "runtime_mode": runtime.runtime_name,
                        "is_simulated": runtime.is_simulated,
                    },
                )
                await release_vm_capacity(db, vm_id=vm.id)
                await db.commit()
                await publish_vm_event(
                    redis,
                    user_id=vm.user_id,
                    vm_id=vm.id,
                    status="stopped",
                    from_status="failed",
                    event_type="vm.cleanup_completed",
                    runtime_mode=runtime.runtime_name,
                    is_simulated=runtime.is_simulated,
                )


async def stop_vm_async(
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    *,
    vm_id: UUID,
    host_vm_id: str | None,
    request_id: str,
    redis: Redis | None = None,
) -> None:
    """Stop and clean up a VM asynchronously and persist stopped/failed state."""
    try:
        result = await runtime.stop_vm(
            RuntimeStopRequest(vm_id=vm_id, host_vm_id=host_vm_id, request_id=request_id)
        )
    except RuntimeOperationError as exc:
        async with session_factory() as db:
            vm = await db.get(Vm, vm_id)
            if vm is not None and vm.status == "stopping":
                await transition_vm_state(
                    db,
                    vm,
                    "failed",
                    failure_code=exc.code,
                    failure_message=exc.message,
                    details={
                        "runtime_mode": runtime.runtime_name,
                        "is_simulated": runtime.is_simulated,
                    },
                )
                await db.commit()
                await publish_vm_event(
                    redis,
                    user_id=vm.user_id,
                    vm_id=vm.id,
                    status="failed",
                    from_status="stopping",
                    event_type="vm.failed",
                    runtime_mode=runtime.runtime_name,
                    is_simulated=runtime.is_simulated,
                )
        return

    async with session_factory() as db:
        vm = await db.get(Vm, vm_id)
        if vm is not None and vm.status in ("stopping", "failed", "expired"):
            prev_status = vm.status
            await transition_vm_state(
                db,
                vm,
                "stopped",
                details={
                    "cleaned_up": result.cleaned_up,
                    "runtime_mode": result.runtime_mode,
                    "is_simulated": result.is_simulated,
                },
            )
            await release_vm_capacity(db, vm_id=vm.id)
            await db.commit()
            await publish_vm_event(
                redis,
                user_id=vm.user_id,
                vm_id=vm.id,
                status="stopped",
                from_status=prev_status,
                event_type="vm.stopped",
                runtime_mode=result.runtime_mode,
                is_simulated=result.is_simulated,
            )


def _matches_existing_vm(
    existing: Vm,
    *,
    profile: VmProfile,
    image: VmImage,
    ttl_seconds: int,
) -> bool:
    existing_ttl = round((existing.expires_at - existing.requested_at).total_seconds())
    return (
        existing.profile_id == profile.id
        and existing.image_id == image.id
        and existing_ttl == ttl_seconds
    )


async def create_vm_request(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    settings: Settings,
    *,
    user: User,
    payload: CreateVmRequest,
    idempotency_key: str,
    request_id: str,
    source_ip: str | None,
    background_tasks: set[asyncio.Task[None]] | None,
    redis: Redis | None = None,
) -> VmAcceptedResponse:
    """Validate request, handle idempotency, persist queued VM, and start async provisioning."""
    profile = await resolve_enabled_profile(db, payload.profile)
    image = await resolve_enabled_image(db, payload.image)
    ttl_seconds = (
        payload.ttl_seconds if payload.ttl_seconds is not None else settings.default_vm_ttl_seconds
    )

    existing = await db.scalar(
        select(Vm).where(Vm.user_id == user.id, Vm.idempotency_key == idempotency_key)
    )
    if existing is not None:
        if not _matches_existing_vm(
            existing, profile=profile, image=image, ttl_seconds=ttl_seconds
        ):
            VM_CREATE_REQUESTS_TOTAL.labels(
                profile=profile.name, outcome="idempotency_conflict"
            ).inc()
            raise AppError(
                code="IDEMPOTENCY_CONFLICT",
                message="Idempotency-Key was already used with a different VM request",
                status_code=status.HTTP_409_CONFLICT,
            )
        VM_CREATE_REQUESTS_TOTAL.labels(profile=profile.name, outcome="idempotent_replay").inc()
        return VmAcceptedResponse(
            id=existing.id,
            status=existing.status,
            status_url=_status_url(settings.api_prefix, existing.id),
            created_at=existing.created_at,
            runtime_mode=runtime.runtime_name,
            is_simulated=runtime.is_simulated,
        )

    await enforce_vm_creation_quota(db, user, ttl_seconds=ttl_seconds, settings=settings)

    now = datetime.now(UTC)
    vm = Vm(
        user_id=user.id,
        profile_id=profile.id,
        image_id=image.id,
        status="queued",
        idempotency_key=idempotency_key,
        requested_at=now,
        expires_at=now + timedelta(seconds=ttl_seconds),
    )
    db.add(vm)

    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raced = await db.scalar(
            select(Vm).where(Vm.user_id == user.id, Vm.idempotency_key == idempotency_key)
        )
        if raced is not None:
            if not _matches_existing_vm(
                raced, profile=profile, image=image, ttl_seconds=ttl_seconds
            ):
                raise AppError(
                    code="IDEMPOTENCY_CONFLICT",
                    message="Idempotency-Key was already used with a different VM request",
                    status_code=status.HTTP_409_CONFLICT,
                ) from exc
            return VmAcceptedResponse(
                id=raced.id,
                status=raced.status,
                status_url=_status_url(settings.api_prefix, raced.id),
                created_at=raced.created_at,
                runtime_mode=runtime.runtime_name,
                is_simulated=runtime.is_simulated,
            )
        raise

    claimed_slot = None
    if settings.enable_prewarmed_pool:
        claimed_slot = await claim_ready_pool_slot(
            db,
            profile_id=profile.id,
            image_id=image.id,
            vm=vm,
            settings=settings,
        )

    if claimed_slot is not None:
        db.add(
            VmEvent(
                vm_id=vm.id,
                event_type="vm.queued",
                from_status=None,
                to_status="queued",
                details={
                    "profile": profile.name,
                    "image": f"{image.name}:{image.version}",
                    "ttl_seconds": ttl_seconds,
                    "host_id": str(claimed_slot.host_id),
                    "pool_slot_id": str(claimed_slot.id),
                    "runtime_mode": runtime.runtime_name,
                    "is_simulated": runtime.is_simulated,
                },
            )
        )
        for stage in ("provisioning", "starting", "ready"):
            await transition_vm_state(
                db,
                vm,
                stage,
                host_vm_id=claimed_slot.host_vm_id,
                event_type=f"vm.{stage}" if stage != "provisioning" else "vm.pool_claimed",
                details={
                    "pool_slot_id": str(claimed_slot.id),
                    "runtime_mode": runtime.runtime_name,
                    "is_simulated": runtime.is_simulated,
                },
            )
        await record_audit_event(
            db,
            action="vm.create_from_pool",
            resource_type="vm",
            user_id=user.id,
            resource_id=vm.id,
            details={
                "profile": profile.name,
                "image": f"{image.name}:{image.version}",
                "pool_slot_id": str(claimed_slot.id),
                "runtime_mode": runtime.runtime_name,
            },
            source_ip=source_ip,
        )
        await db.commit()
        await db.refresh(vm)
        await publish_vm_event(
            redis,
            user_id=vm.user_id,
            vm_id=vm.id,
            status="ready",
            from_status="queued",
            event_type="vm.ready",
            runtime_mode=runtime.runtime_name,
            is_simulated=runtime.is_simulated,
        )
        if vm.ready_at is not None:
            elapsed = (vm.ready_at - vm.requested_at).total_seconds()
            VM_PROVISIONING_DURATION.labels(runtime_mode=runtime.runtime_name).observe(
                max(0.0, elapsed)
            )
        VM_CREATE_REQUESTS_TOTAL.labels(profile=profile.name, outcome="accepted_pool").inc()
        _schedule_background_task(
            background_tasks,
            replenish_pool_once(session_factory, runtime, settings),
        )
        return VmAcceptedResponse(
            id=vm.id,
            status=vm.status,
            status_url=_status_url(settings.api_prefix, vm.id),
            created_at=vm.created_at,
            runtime_mode=runtime.runtime_name,
            is_simulated=runtime.is_simulated,
        )

    selected_host = await reserve_host_for_vm(
        db,
        vm=vm,
        vcpu=profile.vcpu,
        memory_mb=profile.memory_mb,
        settings=settings,
        is_simulated_runtime=runtime.is_simulated,
    )

    db.add(
        VmEvent(
            vm_id=vm.id,
            event_type="vm.queued",
            from_status=None,
            to_status="queued",
            details={
                "profile": profile.name,
                "image": f"{image.name}:{image.version}",
                "ttl_seconds": ttl_seconds,
                "host_id": str(selected_host.id),
                "runtime_mode": runtime.runtime_name,
                "is_simulated": runtime.is_simulated,
            },
        )
    )
    await record_audit_event(
        db,
        action="vm.create_requested",
        resource_type="vm",
        user_id=user.id,
        resource_id=vm.id,
        details={
            "profile": profile.name,
            "image": f"{image.name}:{image.version}",
            "runtime_mode": runtime.runtime_name,
        },
        source_ip=source_ip,
    )
    await db.commit()
    await db.refresh(vm)
    await publish_vm_event(
        redis,
        user_id=vm.user_id,
        vm_id=vm.id,
        status="queued",
        from_status=None,
        event_type="vm.queued",
        runtime_mode=runtime.runtime_name,
        is_simulated=runtime.is_simulated,
    )

    VM_CREATE_REQUESTS_TOTAL.labels(profile=profile.name, outcome="accepted").inc()

    profile_data: dict[str, object] = {
        "name": profile.name,
        "vcpu": profile.vcpu,
        "memory_mb": profile.memory_mb,
        "disk_mb": profile.disk_mb,
    }
    image_data: dict[str, object] = {
        "name": image.name,
        "version": image.version,
        "kernel_digest": image.kernel_digest,
        "rootfs_digest": image.rootfs_digest,
    }
    _schedule_background_task(
        background_tasks,
        provision_vm_async(
            session_factory,
            runtime,
            vm_id=vm.id,
            profile_data=profile_data,
            image_data=image_data,
            request_id=request_id,
            redis=redis,
        ),
    )

    return VmAcceptedResponse(
        id=vm.id,
        status=vm.status,
        status_url=_status_url(settings.api_prefix, vm.id),
        created_at=vm.created_at,
        runtime_mode=runtime.runtime_name,
        is_simulated=runtime.is_simulated,
    )


async def list_user_vms(
    db: AsyncSession,
    runtime: VMRuntimeAdapter,
    *,
    user_id: UUID,
    limit: int,
    cursor: str | None,
) -> VmListResponse:
    """List VMs owned by the caller with keyset cursor pagination."""
    stmt = (
        select(Vm)
        .options(selectinload(Vm.profile), selectinload(Vm.image))
        .where(Vm.user_id == user_id)
    )
    if cursor is not None:
        cursor_ts, cursor_id = _decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                Vm.created_at < cursor_ts,
                and_(Vm.created_at == cursor_ts, Vm.id < cursor_id),
            )
        )

    stmt = stmt.order_by(Vm.created_at.desc(), Vm.id.desc()).limit(limit + 1)
    rows = list((await db.scalars(stmt)).all())

    has_more = len(rows) > limit
    page_rows = rows[:limit]
    next_cursor = _encode_cursor(page_rows[-1].created_at, page_rows[-1].id) if has_more else None

    return VmListResponse(
        items=[_to_detail_response(vm, runtime) for vm in page_rows],
        next_cursor=next_cursor,
    )


async def _load_owned_vm(
    db: AsyncSession,
    *,
    vm_id: UUID,
    current_user: User,
    source_ip: str | None,
) -> Vm:
    stmt = (
        select(Vm).options(selectinload(Vm.profile), selectinload(Vm.image)).where(Vm.id == vm_id)
    )
    vm = await db.scalar(stmt)
    if vm is None:
        raise AppError(
            code="VM_NOT_FOUND",
            message="VM not found",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    try:
        assert_resource_owner(vm.user_id, current_user)
    except AppError:
        await record_audit_event(
            db,
            action="vm.access_denied",
            resource_type="vm",
            user_id=current_user.id,
            resource_id=vm.id,
            source_ip=source_ip,
            commit=True,
        )
        raise

    if current_user.id != vm.user_id and current_user.role == "admin":
        await record_audit_event(
            db,
            action="vm.admin_access",
            resource_type="vm",
            user_id=current_user.id,
            resource_id=vm.id,
            source_ip=source_ip,
            commit=True,
        )

    return vm


async def get_vm_detail(
    db: AsyncSession,
    runtime: VMRuntimeAdapter,
    *,
    vm_id: UUID,
    current_user: User,
    source_ip: str | None,
) -> VmDetailResponse:
    """Return VM status and timestamps after enforcing ownership."""
    vm = await _load_owned_vm(db, vm_id=vm_id, current_user=current_user, source_ip=source_ip)
    return _to_detail_response(vm, runtime)


async def request_vm_delete(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    runtime: VMRuntimeAdapter,
    settings: Settings,
    *,
    vm_id: UUID,
    current_user: User,
    request_id: str,
    source_ip: str | None,
    background_tasks: set[asyncio.Task[None]] | None,
    redis: Redis | None = None,
) -> VmAcceptedResponse:
    """Request asynchronous VM stop and cleanup."""
    vm = await _load_owned_vm(db, vm_id=vm_id, current_user=current_user, source_ip=source_ip)

    if vm.status in ("stopping", "stopped"):
        return VmAcceptedResponse(
            id=vm.id,
            status=vm.status,
            status_url=_status_url(settings.api_prefix, vm.id),
            created_at=vm.created_at,
            runtime_mode=runtime.runtime_name,
            is_simulated=runtime.is_simulated,
        )

    if vm.status == "ready":
        await transition_vm_state(
            db,
            vm,
            "stopping",
            details={"runtime_mode": runtime.runtime_name, "is_simulated": runtime.is_simulated},
        )
    elif vm.status in ("failed", "expired"):
        await record_audit_event(
            db,
            action="vm.cleanup_requested",
            resource_type="vm",
            user_id=current_user.id,
            resource_id=vm.id,
            source_ip=source_ip,
        )
        await db.commit()
        _schedule_background_task(
            background_tasks,
            stop_vm_async(
                session_factory,
                runtime,
                vm_id=vm.id,
                host_vm_id=vm.host_vm_id,
                request_id=request_id,
                redis=redis,
            ),
        )
        return VmAcceptedResponse(
            id=vm.id,
            status=vm.status,
            status_url=_status_url(settings.api_prefix, vm.id),
            created_at=vm.created_at,
            runtime_mode=runtime.runtime_name,
            is_simulated=runtime.is_simulated,
        )
    else:
        raise AppError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot delete VM while in '{vm.status}' state",
            status_code=status.HTTP_409_CONFLICT,
        )

    await record_audit_event(
        db,
        action="vm.delete_requested",
        resource_type="vm",
        user_id=current_user.id,
        resource_id=vm.id,
        source_ip=source_ip,
    )
    await db.commit()
    await db.refresh(vm)
    await publish_vm_event(
        redis,
        user_id=vm.user_id,
        vm_id=vm.id,
        status="stopping",
        from_status="ready",
        event_type="vm.stopping",
        runtime_mode=runtime.runtime_name,
        is_simulated=runtime.is_simulated,
    )

    _schedule_background_task(
        background_tasks,
        stop_vm_async(
            session_factory,
            runtime,
            vm_id=vm.id,
            host_vm_id=vm.host_vm_id,
            request_id=request_id,
            redis=redis,
        ),
    )

    return VmAcceptedResponse(
        id=vm.id,
        status=vm.status,
        status_url=_status_url(settings.api_prefix, vm.id),
        created_at=vm.created_at,
        runtime_mode=runtime.runtime_name,
        is_simulated=runtime.is_simulated,
    )


async def list_vm_events(
    db: AsyncSession,
    *,
    vm_id: UUID,
    current_user: User,
    source_ip: str | None,
) -> list[VmEventResponse]:
    """Return chronological lifecycle events for an owned VM."""
    await _load_owned_vm(db, vm_id=vm_id, current_user=current_user, source_ip=source_ip)
    stmt = (
        select(VmEvent)
        .where(VmEvent.vm_id == vm_id)
        .order_by(VmEvent.created_at.asc(), VmEvent.id.asc())
    )
    events = (await db.scalars(stmt)).all()
    return [VmEventResponse.model_validate(item) for item in events]
