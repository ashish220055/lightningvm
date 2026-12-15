"""Tests for internal host registration, heartbeats, reconciliation, and FirecrackerRuntime."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.config import Settings
from app.db.models.audit import AuditLog
from app.db.models.host import Host, HostHeartbeat
from app.db.models.user import User
from app.db.models.vm import Vm
from app.db.session import create_engine_and_sessionmaker
from app.integrations.firecracker_runtime import FirecrackerRuntimeAdapter
from app.integrations.host_agent_client import HostAgentClient
from app.integrations.vm_runtime import (
    RuntimeCreateRequest,
    RuntimeOperationError,
    RuntimeStopRequest,
)

pytestmark = pytest.mark.usefixtures("clean_state")


async def test_internal_host_routes_reject_unauthenticated_and_user_tokens(
    client: AsyncClient,
) -> None:
    """Customer JWTs and missing credentials cannot call /internal/hosts/*."""
    await client.post(
        "/api/v1/auth/register",
        json={"email": "pub@example.com", "password": "StrongPassword123!"},
    )
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": "pub@example.com", "password": "StrongPassword123!"},
    )
    user_jwt = login.json()["access_token"]

    payload = {
        "name": "node-1",
        "agent_identity": "agent-1",
        "total_vcpu": 4,
        "total_memory_mb": 4096,
    }
    no_auth = await client.post("/internal/hosts/register", json=payload)
    assert no_auth.status_code == 401

    wrong_auth = await client.post(
        "/internal/hosts/register",
        headers={"Authorization": f"Bearer {user_jwt}"},
        json=payload,
    )
    assert wrong_auth.status_code == 401

    shared_token_attempt = await client.post(
        "/internal/hosts/register",
        headers={"Authorization": "Bearer replace-with-local-dev-host-agent-token"},
        json=payload,
    )
    assert shared_token_attempt.status_code == 401


async def test_host_register_heartbeat_and_reconcile(
    client: AsyncClient,
    test_settings: Settings,
) -> None:
    """Host Agent exchanges bootstrap credential for per-host token, heartbeats, and reconciles."""
    admin_headers = {"Authorization": f"Bearer {test_settings.host_admin_token.get_secret_value()}"}
    boot_resp = await client.post(
        "/internal/hosts/credentials/bootstrap",
        headers=admin_headers,
        json={"agent_identity": "agent-kvm-01", "expires_in_minutes": 30},
    )
    assert boot_resp.status_code == 201
    boot_headers = {"Authorization": f"Bearer {boot_resp.json()['token']}"}

    reg_resp = await client.post(
        "/internal/hosts/register",
        headers=boot_headers,
        json={
            "name": "kvm-node-01",
            "agent_identity": "agent-kvm-01",
            "total_vcpu": 8,
            "total_memory_mb": 16384,
            "firecracker_version": "v1.18.0",
            "kernel_version": "6.1.155",
        },
    )
    assert reg_resp.status_code == 200
    host_id = reg_resp.json()["host_id"]
    assert reg_resp.json()["status"] == "online"
    agent_token = reg_resp.json()["agent_token"]
    assert agent_token and agent_token.startswith("lvm_agent_")
    agent_headers = {"Authorization": f"Bearer {agent_token}"}

    hb_resp = await client.post(
        f"/internal/hosts/{host_id}/heartbeat",
        headers=agent_headers,
        json={"available_vcpu": 6, "available_memory_mb": 14336, "running_vm_count": 2},
    )
    assert hb_resp.status_code == 200
    assert hb_resp.json()["status"] == "ok"

    # Seed two VMs assigned to this host: one active on host, one orphaned/crashed
    engine, session_factory = create_engine_and_sessionmaker(test_settings)
    try:
        async with session_factory() as db:
            user = User(email="reconcile@example.com", password_hash="hash")
            db.add(user)
            await db.flush()

            host = await db.get(Host, UUID(host_id))
            assert host is not None
            host.reserved_vcpu = 2
            host.reserved_memory_mb = 512

            now = datetime.now(UTC)
            vm_alive = Vm(
                user_id=user.id,
                profile_id=UUID("11111111-1111-4111-8111-111111111101"),
                image_id=UUID("22222222-2222-4222-8222-222222222201"),
                host_id=host.id,
                host_vm_id="fc-alive-1",
                capacity_reserved=True,
                status="ready",
                idempotency_key="rec-1",
                requested_at=now,
                expires_at=now + timedelta(seconds=600),
            )
            vm_missing = Vm(
                user_id=user.id,
                profile_id=UUID("11111111-1111-4111-8111-111111111101"),
                image_id=UUID("22222222-2222-4222-8222-222222222201"),
                host_id=host.id,
                host_vm_id="fc-missing-2",
                capacity_reserved=True,
                status="ready",
                idempotency_key="rec-2",
                requested_at=now,
                expires_at=now + timedelta(seconds=600),
            )
            db.add_all([vm_alive, vm_missing])
            await db.commit()
            vm_alive_id = vm_alive.id
            vm_missing_id = vm_missing.id
    finally:
        await engine.dispose()

    rec_resp = await client.post(
        f"/internal/hosts/{host_id}/reconcile",
        headers=agent_headers,
        json={"active_host_vm_ids": ["fc-alive-1"]},
    )
    assert rec_resp.status_code == 200
    assert rec_resp.json()["reconciled_missing_vm_ids"] == [str(vm_missing_id)]

    engine, session_factory = create_engine_and_sessionmaker(test_settings)
    try:
        async with session_factory() as db:
            alive = await db.get(Vm, vm_alive_id)
            missing = await db.get(Vm, vm_missing_id)
            host = await db.get(Host, UUID(host_id))
            assert alive is not None and alive.status == "ready"
            assert missing is not None and missing.status == "stopped"
            assert missing.failure_code == "HOST_VM_MISSING_ON_RECONCILE"
            assert host is not None and host.reserved_vcpu == 1 and host.reserved_memory_mb == 256

            heartbeats = (await db.scalars(select(HostHeartbeat))).all()
            assert len(heartbeats) == 1
            audits = (await db.scalars(select(AuditLog))).all()
            assert any(a.action == "host.registered" for a in audits)
            assert any(a.action == "host.reconciled_missing_vms" for a in audits)
    finally:
        await engine.dispose()


async def test_firecracker_runtime_adapter_create_stop_and_error_mapping() -> None:
    """FirecrackerRuntimeAdapter communicates over HostAgentClient and maps errors cleanly."""
    seen_auth: list[str] = []
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("Authorization", ""))
        seen_headers.append(dict(request.headers))
        if request.method == "POST" and request.url.path == "/vms":
            return httpx.Response(
                201,
                json={
                    "host_vm_id": "fc-123",
                    "status": "ready",
                    "runtime_mode": "firecracker",
                    "is_simulated": False,
                },
            )
        if request.method == "DELETE" and request.url.path == "/vms/fc-123":
            return httpx.Response(200, json={"host_vm_id": "fc-123", "cleaned_up": True})
        return httpx.Response(404, json={"error": {"code": "VM_NOT_FOUND", "message": "missing"}})

    agent_client = HostAgentClient(
        base_url="http://agent.internal",
        shared_token="secret-agent-token",
        transport=httpx.MockTransport(handler),
    )
    adapter = FirecrackerRuntimeAdapter(agent_client)
    assert adapter.runtime_name == "firecracker"
    assert adapter.is_simulated is False

    stages: list[str] = []

    async def on_stage(stage: str, _host_vm_id: str | None) -> None:
        stages.append(stage)

    req = RuntimeCreateRequest(
        vm_id=UUID("11111111-1111-4111-8111-111111111199"),
        profile_name="small",
        vcpu=1,
        memory_mb=256,
        disk_mb=512,
        image_name="python-slim-v1",
        image_version="1.0.0",
        kernel_digest="sha256:k",
        rootfs_digest="sha256:r",
        request_id="req-fc-1",
    )
    created = await adapter.create_vm(req, on_stage=on_stage)
    assert created.host_vm_id == "fc-123"
    assert created.is_simulated is False
    assert stages == ["provisioning", "starting"]
    assert seen_auth[0] == "Bearer secret-agent-token"
    assert "x-request-signature" in {k.lower() for k in seen_headers[0]}
    assert "x-request-timestamp" in {k.lower() for k in seen_headers[0]}
    assert "x-request-nonce" in {k.lower() for k in seen_headers[0]}
    assert "x-request-id" in {k.lower() for k in seen_headers[0]}

    stopped = await adapter.stop_vm(
        RuntimeStopRequest(vm_id=req.vm_id, host_vm_id="fc-123", request_id="req-fc-stop")
    )
    assert stopped.cleaned_up is True
    assert stopped.is_simulated is False

    # Error mapping on 504 timeout from Host Agent
    def timeout_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            504,
            json={"error": {"code": "GUEST_READINESS_TIMEOUT", "message": "timed out"}},
        )

    bad_adapter = FirecrackerRuntimeAdapter(
        HostAgentClient(
            base_url="http://agent.internal",
            shared_token="secret-agent-token",
            transport=httpx.MockTransport(timeout_handler),
        )
    )
    with pytest.raises(RuntimeOperationError) as exc:
        await bad_adapter.create_vm(req)
    assert exc.value.code == "GUEST_READINESS_TIMEOUT"
