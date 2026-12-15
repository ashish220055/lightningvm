"""Service logic for host registration, revocable credentials, heartbeats, and reconciliation."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.security import generate_prefixed_token, hash_api_key
from app.db.models.host import Host, HostAgentCredential, HostHeartbeat
from app.db.models.vm import Vm
from app.modules.audit.service import record_audit_event
from app.modules.hosts.schemas import (
    HostCredentialIssuedResponse,
    HostCredentialMetadataResponse,
    HostHeartbeatRequest,
    HostHeartbeatResponse,
    HostReconcileRequest,
    HostReconcileResponse,
    HostRegisterRequest,
    HostRegisterResponse,
    HostStatusUpdateRequest,
    HostSummaryResponse,
    IssueBootstrapCredentialRequest,
    IssueHostCredentialRequest,
)
from app.modules.scheduler.service import release_vm_capacity
from app.modules.vms.state_machine import transition_vm_state

NON_TERMINAL_VM_STATUSES = ("queued", "provisioning", "starting", "ready", "stopping")
HOST_BOOTSTRAP_TOKEN_PREFIX = "lvm_boot_"
HOST_AGENT_TOKEN_PREFIX = "lvm_agent_"


def _to_credential_metadata(cred: HostAgentCredential) -> HostCredentialMetadataResponse:
    return HostCredentialMetadataResponse(
        id=cred.id,
        host_id=cred.host_id,
        agent_identity=cred.agent_identity,
        credential_type=cred.credential_type,  # type: ignore[arg-type]
        token_prefix=cred.token_prefix,
        expires_at=cred.expires_at,
        revoked_at=cred.revoked_at,
        last_used_at=cred.last_used_at,
        created_at=cred.created_at,
    )


def _to_credential_issued(
    cred: HostAgentCredential, raw_token: str
) -> HostCredentialIssuedResponse:
    return HostCredentialIssuedResponse(
        id=cred.id,
        host_id=cred.host_id,
        agent_identity=cred.agent_identity,
        credential_type=cred.credential_type,  # type: ignore[arg-type]
        token_prefix=cred.token_prefix,
        expires_at=cred.expires_at,
        revoked_at=cred.revoked_at,
        last_used_at=cred.last_used_at,
        created_at=cred.created_at,
        token=raw_token,
    )


async def authenticate_host_credential(
    db: AsyncSession,
    *,
    raw_token: str,
    settings: Settings,
    allow_bootstrap: bool,
    expected_host_id: UUID | None = None,
    source_ip: str | None = None,
) -> HostAgentCredential:
    """Validate per-host or bootstrap bearer token against hashed DB records."""
    token_hash = hash_api_key(raw_token, settings.api_key_pepper.get_secret_value())
    cred = await db.scalar(
        select(HostAgentCredential).where(HostAgentCredential.token_hash == token_hash)
    )
    if cred is None:
        raise AppError(
            code="INVALID_AGENT_CREDENTIAL",
            message="Invalid host agent credentials",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    now = datetime.now(UTC)
    if cred.revoked_at is not None:
        raise AppError(
            code="AGENT_CREDENTIAL_REVOKED",
            message="Host agent credential has been revoked",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    if cred.expires_at is not None and cred.expires_at <= now:
        raise AppError(
            code="AGENT_CREDENTIAL_EXPIRED",
            message="Host agent credential has expired",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    if not allow_bootstrap and cred.credential_type != "agent":
        raise AppError(
            code="BOOTSTRAP_CREDENTIAL_NOT_ALLOWED",
            message="Bootstrap credential cannot be used for runtime host operations",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    if expected_host_id is not None and cred.host_id != expected_host_id:
        await record_audit_event(
            db,
            action="host.impersonation_denied",
            resource_type="host",
            resource_id=expected_host_id,
            details={
                "credential_host_id": str(cred.host_id) if cred.host_id else None,
                "agent_identity": cred.agent_identity,
            },
            source_ip=source_ip,
            commit=True,
        )
        raise AppError(
            code="HOST_IDENTITY_MISMATCH",
            message="Authenticated credential does not belong to target host",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    return cred


async def issue_bootstrap_credential(
    db: AsyncSession,
    *,
    payload: IssueBootstrapCredentialRequest,
    settings: Settings,
    source_ip: str | None,
) -> HostCredentialIssuedResponse:
    """Issue a short-lived, single-use bootstrap credential scoped to agent_identity."""
    now = datetime.now(UTC)
    raw_token, token_prefix, token_hash = generate_prefixed_token(
        HOST_BOOTSTRAP_TOKEN_PREFIX,
        settings.api_key_pepper.get_secret_value(),
    )
    cred = HostAgentCredential(
        host_id=None,
        agent_identity=payload.agent_identity,
        credential_type="bootstrap",
        token_prefix=token_prefix,
        token_hash=token_hash,
        expires_at=now + timedelta(minutes=payload.expires_in_minutes),
    )
    db.add(cred)
    await db.flush()

    await record_audit_event(
        db,
        action="host_credential.bootstrap_issued",
        resource_type="host_credential",
        resource_id=cred.id,
        details={"agent_identity": cred.agent_identity, "token_prefix": cred.token_prefix},
        source_ip=source_ip,
    )
    await db.commit()
    await db.refresh(cred)
    return _to_credential_issued(cred, raw_token)


async def issue_host_credential(
    db: AsyncSession,
    *,
    host_id: UUID,
    payload: IssueHostCredentialRequest,
    settings: Settings,
    source_ip: str | None,
    rotate_existing: bool = False,
) -> HostCredentialIssuedResponse:
    """Issue (or atomically rotate) a per-host agent credential bound to host_id."""
    host = await db.get(Host, host_id)
    if host is None:
        raise AppError(
            code="HOST_NOT_FOUND",
            message="Compute host not found",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    now = datetime.now(UTC)
    if rotate_existing:
        existing = list(
            (
                await db.scalars(
                    select(HostAgentCredential).where(
                        HostAgentCredential.host_id == host.id,
                        HostAgentCredential.credential_type == "agent",
                        HostAgentCredential.revoked_at.is_(None),
                    )
                )
            ).all()
        )
        for item in existing:
            item.revoked_at = now

    raw_token, token_prefix, token_hash = generate_prefixed_token(
        HOST_AGENT_TOKEN_PREFIX,
        settings.api_key_pepper.get_secret_value(),
    )
    expires_at = (
        now + timedelta(days=payload.expires_in_days)
        if payload.expires_in_days is not None
        else None
    )
    cred = HostAgentCredential(
        host_id=host.id,
        agent_identity=host.agent_identity,
        credential_type="agent",
        token_prefix=token_prefix,
        token_hash=token_hash,
        expires_at=expires_at,
    )
    db.add(cred)
    await db.flush()

    await record_audit_event(
        db,
        action="host_credential.rotated" if rotate_existing else "host_credential.issued",
        resource_type="host_credential",
        resource_id=cred.id,
        details={
            "host_id": str(host.id),
            "agent_identity": host.agent_identity,
            "token_prefix": cred.token_prefix,
        },
        source_ip=source_ip,
    )
    await db.commit()
    await db.refresh(cred)
    return _to_credential_issued(cred, raw_token)


async def list_host_credentials(
    db: AsyncSession,
    *,
    host_id: UUID,
) -> list[HostCredentialMetadataResponse]:
    """List non-secret metadata for all credentials bound to a compute host."""
    host = await db.get(Host, host_id)
    if host is None:
        raise AppError(
            code="HOST_NOT_FOUND",
            message="Compute host not found",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    rows = (
        await db.scalars(
            select(HostAgentCredential)
            .where(HostAgentCredential.host_id == host.id)
            .order_by(HostAgentCredential.created_at.desc())
        )
    ).all()
    return [_to_credential_metadata(row) for row in rows]


async def revoke_host_credential(
    db: AsyncSession,
    *,
    host_id: UUID,
    credential_id: UUID,
    source_ip: str | None,
) -> None:
    """Immediately revoke a per-host agent credential."""
    cred = await db.scalar(
        select(HostAgentCredential).where(
            HostAgentCredential.id == credential_id,
            HostAgentCredential.host_id == host_id,
        )
    )
    if cred is None:
        raise AppError(
            code="HOST_CREDENTIAL_NOT_FOUND",
            message="Host credential not found",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    if cred.revoked_at is None:
        cred.revoked_at = datetime.now(UTC)
        await record_audit_event(
            db,
            action="host_credential.revoked",
            resource_type="host_credential",
            resource_id=cred.id,
            details={"host_id": str(host_id), "token_prefix": cred.token_prefix},
            source_ip=source_ip,
        )
        await db.commit()


async def register_host(
    db: AsyncSession,
    payload: HostRegisterRequest,
    *,
    credential: HostAgentCredential,
    settings: Settings,
    source_ip: str | None,
) -> HostRegisterResponse:
    """Register or refresh a compute host authenticated by a bootstrap or agent credential."""
    if credential.agent_identity != payload.agent_identity:
        await record_audit_event(
            db,
            action="host_credential.identity_mismatch",
            resource_type="host_credential",
            resource_id=credential.id,
            details={
                "expected_identity": credential.agent_identity,
                "claimed_identity": payload.agent_identity,
            },
            source_ip=source_ip,
            commit=True,
        )
        raise AppError(
            code="AGENT_IDENTITY_MISMATCH",
            message="Authenticated credential does not match claimed agent_identity",
            status_code=status.HTTP_403_FORBIDDEN,
        )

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
        if credential.credential_type == "agent" and credential.host_id != host.id:
            raise AppError(
                code="HOST_IDENTITY_MISMATCH",
                message="Agent credential belongs to a different host record",
                status_code=status.HTTP_403_FORBIDDEN,
            )
        host.name = payload.name
        host.agent_identity = payload.agent_identity
        host.status = "online"
        host.total_vcpu = payload.total_vcpu
        host.total_memory_mb = payload.total_memory_mb
        host.firecracker_version = payload.firecracker_version
        host.kernel_version = payload.kernel_version
        host.last_heartbeat_at = now

    issued_agent_token: str | None = None
    active_credential_id: UUID = credential.id

    if credential.credential_type == "bootstrap":
        # Consume one-time bootstrap credential and issue dedicated per-host agent credential
        credential.host_id = host.id
        credential.last_used_at = now
        credential.revoked_at = now

        raw_agent_token, token_prefix, token_hash = generate_prefixed_token(
            HOST_AGENT_TOKEN_PREFIX,
            settings.api_key_pepper.get_secret_value(),
        )
        agent_cred = HostAgentCredential(
            host_id=host.id,
            agent_identity=host.agent_identity,
            credential_type="agent",
            token_prefix=token_prefix,
            token_hash=token_hash,
            expires_at=now + timedelta(days=90),
            last_used_at=now,
        )
        db.add(agent_cred)
        await db.flush()
        active_credential_id = agent_cred.id
        issued_agent_token = raw_agent_token
        await record_audit_event(
            db,
            action="host_credential.exchanged",
            resource_type="host_credential",
            resource_id=agent_cred.id,
            details={"host_id": str(host.id), "token_prefix": token_prefix},
            source_ip=source_ip,
        )
    else:
        credential.last_used_at = now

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
        credential_id=active_credential_id,
        agent_token=issued_agent_token,
    )


async def record_host_heartbeat(
    db: AsyncSession,
    host_id: UUID,
    payload: HostHeartbeatRequest,
    *,
    credential: HostAgentCredential,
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
    credential.last_used_at = now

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
    credential: HostAgentCredential,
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

    credential.last_used_at = datetime.now(UTC)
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
        await release_vm_capacity(db, vm_id=vm.id)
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


async def list_hosts(db: AsyncSession) -> list[HostSummaryResponse]:
    """Return all registered hosts ordered by name."""
    hosts = (await db.scalars(select(Host).order_by(Host.name.asc()))).all()
    return [
        HostSummaryResponse(
            id=h.id,
            name=h.name,
            agent_identity=h.agent_identity,
            status=h.status,
            total_vcpu=h.total_vcpu,
            total_memory_mb=h.total_memory_mb,
            reserved_vcpu=h.reserved_vcpu,
            reserved_memory_mb=h.reserved_memory_mb,
            last_heartbeat_at=h.last_heartbeat_at,
        )
        for h in hosts
    ]


async def update_host_status(
    db: AsyncSession,
    host_id: UUID,
    payload: HostStatusUpdateRequest,
    *,
    source_ip: str | None,
) -> HostSummaryResponse:
    """Update a compute host's operational status (online, offline, draining, maintenance)."""
    host = await db.get(Host, host_id)
    if host is None:
        raise AppError(
            code="HOST_NOT_FOUND",
            message="Compute host not found",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    previous_status = host.status
    host.status = payload.status
    await record_audit_event(
        db,
        action="host.status_changed",
        resource_type="host",
        resource_id=host.id,
        details={"from_status": previous_status, "to_status": payload.status},
        source_ip=source_ip,
    )
    await db.commit()
    await db.refresh(host)
    return HostSummaryResponse(
        id=host.id,
        name=host.name,
        agent_identity=host.agent_identity,
        status=host.status,
        total_vcpu=host.total_vcpu,
        total_memory_mb=host.total_memory_mb,
        reserved_vcpu=host.reserved_vcpu,
        reserved_memory_mb=host.reserved_memory_mb,
        last_heartbeat_at=host.last_heartbeat_at,
    )
