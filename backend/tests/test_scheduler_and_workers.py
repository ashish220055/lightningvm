"""Tests for least-loaded scheduler, concurrent capacity reservations, workers, and summary."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from app.core.config import Settings
from app.db.models.host import Host
from app.db.models.vm import Vm
from app.db.session import create_engine_and_sessionmaker
from app.integrations.mock_runtime import MockRuntimeAdapter
from app.main import create_app
from app.modules.scheduler.service import release_vm_capacity
from app.modules.scheduler.workers import expire_due_vms_once, reconcile_cluster_once

pytestmark = pytest.mark.usefixtures("clean_state")


async def _register_and_login(client: AsyncClient, email: str) -> dict[str, str]:
    await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "StrongPassword123!"},
    )
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPassword123!"},
    )
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def _register_host(
    client: AsyncClient,
    settings: Settings,
    *,
    name: str,
    agent_identity: str,
    total_vcpu: int,
    total_memory_mb: int,
) -> str:
    admin_headers = {"Authorization": f"Bearer {settings.host_admin_token.get_secret_value()}"}
    boot = await client.post(
        "/internal/hosts/credentials/bootstrap",
        headers=admin_headers,
        json={"agent_identity": agent_identity, "expires_in_minutes": 30},
    )
    assert boot.status_code == 201
    resp = await client.post(
        "/internal/hosts/register",
        headers={"Authorization": f"Bearer {boot.json()['token']}"},
        json={
            "name": name,
            "agent_identity": agent_identity,
            "total_vcpu": total_vcpu,
            "total_memory_mb": total_memory_mb,
        },
    )
    assert resp.status_code == 200
    return str(resp.json()["host_id"])


async def _wait_vm_status(
    client: AsyncClient,
    vm_id: str,
    headers: dict[str, str],
    wanted: set[str],
) -> dict:
    for _ in range(120):
        resp = await client.get(f"/api/v1/vms/{vm_id}", headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        if data["status"] in wanted:
            return data
        await asyncio.sleep(0.02)
    raise AssertionError(f"Timed out waiting for VM {vm_id} in {wanted}")


async def test_concurrent_requests_cannot_over_reserve_host_capacity(
    test_settings: Settings,
) -> None:
    """Two concurrent VM creates on a 1-vCPU host allow only one reservation."""
    custom_settings = test_settings.model_copy(
        update={"default_user_max_concurrent_vms": 5, "enable_background_workers": False}
    )
    runtime = MockRuntimeAdapter(step_delay_seconds=0.01)
    app = create_app(custom_settings, runtime_adapter=runtime)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            host_id = await _register_host(
                ac,
                custom_settings,
                name="tiny-node",
                agent_identity="tiny-agent",
                total_vcpu=1,
                total_memory_mb=256,
            )
            headers_a = await _register_and_login(ac, "racea@example.com")
            headers_b = await _register_and_login(ac, "raceb@example.com")

            r1, r2 = await asyncio.gather(
                ac.post(
                    "/api/v1/vms",
                    headers={**headers_a, "Idempotency-Key": "race-1"},
                    json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
                ),
                ac.post(
                    "/api/v1/vms",
                    headers={**headers_b, "Idempotency-Key": "race-2"},
                    json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
                ),
            )
            statuses = sorted([r1.status_code, r2.status_code])
            assert statuses == [202, 503]

            winner_resp, winner_hdr = (r1, headers_a) if r1.status_code == 202 else (r2, headers_b)
            loser_resp = r2 if r1.status_code == 202 else r1
            assert loser_resp.json()["error"]["code"] == "NO_CAPACITY_AVAILABLE"

            winner_id = winner_resp.json()["id"]
            await _wait_vm_status(ac, winner_id, winner_hdr, {"ready"})

            engine, session_factory = create_engine_and_sessionmaker(custom_settings)
            try:
                async with session_factory() as db:
                    host = await db.get(Host, UUID(host_id))
                    assert host is not None
                    assert host.reserved_vcpu == 1
                    assert host.reserved_memory_mb == 256
            finally:
                await engine.dispose()


async def test_least_loaded_selection_offline_stale_and_draining_hosts(
    test_settings: Settings,
) -> None:
    """Scheduler selects least-loaded online fresh host and excludes offline/stale/draining."""
    custom_settings = test_settings.model_copy(
        update={"host_heartbeat_timeout_seconds": 30, "enable_background_workers": False}
    )
    runtime = MockRuntimeAdapter(step_delay_seconds=0.005)
    app = create_app(custom_settings, runtime_adapter=runtime)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            busy_id = await _register_host(
                ac,
                custom_settings,
                name="busy-node",
                agent_identity="busy-agent",
                total_vcpu=4,
                total_memory_mb=2048,
            )
            idle_id = await _register_host(
                ac,
                custom_settings,
                name="idle-node",
                agent_identity="idle-agent",
                total_vcpu=4,
                total_memory_mb=2048,
            )

            # Give busy-node existing load
            engine, session_factory = create_engine_and_sessionmaker(custom_settings)
            try:
                async with session_factory() as db:
                    await db.execute(
                        update(Host)
                        .where(Host.id == UUID(busy_id))
                        .values(reserved_vcpu=3, reserved_memory_mb=1536)
                    )
                    await db.commit()
            finally:
                await engine.dispose()

            headers = await _register_and_login(ac, "sched@example.com")
            vm_resp = await ac.post(
                "/api/v1/vms",
                headers={**headers, "Idempotency-Key": "least-loaded-1"},
                json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
            )
            assert vm_resp.status_code == 202
            vm_id = vm_resp.json()["id"]
            detail = await _wait_vm_status(ac, vm_id, headers, {"ready"})
            assert detail["host_id"] == idle_id

            # Drain idle-node and mark busy-node offline; existing VM stays runnable,
            # while new placement is rejected.
            admin_token = custom_settings.host_admin_token.get_secret_value()
            agent_hdr = {"Authorization": f"Bearer {admin_token}"}
            assert (
                await ac.post(
                    f"/internal/hosts/{idle_id}/status",
                    headers=agent_hdr,
                    json={"status": "draining"},
                )
            ).status_code == 200
            assert (
                await ac.post(
                    f"/internal/hosts/{busy_id}/status",
                    headers=agent_hdr,
                    json={"status": "offline"},
                )
            ).status_code == 200

            blocked = await ac.post(
                "/api/v1/vms",
                headers={**headers, "Idempotency-Key": "draining-blocked"},
                json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
            )
            assert blocked.status_code == 503
            assert blocked.json()["error"]["code"] == "NO_CAPACITY_AVAILABLE"

            # Existing VM on draining host can still execute and delete cleanly
            exec_resp = await ac.post(
                f"/api/v1/vms/{vm_id}/executions",
                headers=headers,
                json={"command": 'python3 -c "print(1 + 1)"', "timeout_seconds": 5},
            )
            assert exec_resp.status_code == 202
            del_resp = await ac.delete(f"/api/v1/vms/{vm_id}", headers=headers)
            assert del_resp.status_code == 202
            await _wait_vm_status(ac, vm_id, headers, {"stopped"})

            # Stale heartbeat host is also ineligible even if status=='online'
            assert (
                await ac.post(
                    f"/internal/hosts/{idle_id}/status",
                    headers=agent_hdr,
                    json={"status": "online"},
                )
            ).status_code == 200
            engine, session_factory = create_engine_and_sessionmaker(custom_settings)
            try:
                async with session_factory() as db:
                    await db.execute(
                        update(Host)
                        .where(Host.id == UUID(idle_id))
                        .values(last_heartbeat_at=datetime.now(UTC) - timedelta(seconds=120))
                    )
                    await db.commit()
            finally:
                await engine.dispose()

            stale_blocked = await ac.post(
                "/api/v1/vms",
                headers={**headers, "Idempotency-Key": "stale-blocked"},
                json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
            )
            assert stale_blocked.status_code == 503


async def test_failed_provisioning_and_delete_release_capacity_once(
    test_settings: Settings,
) -> None:
    """Failed boot releases capacity; DELETE releases capacity idempotently once."""
    custom_settings = test_settings.model_copy(update={"enable_background_workers": False})
    runtime = MockRuntimeAdapter(step_delay_seconds=0.005)
    app = create_app(custom_settings, runtime_adapter=runtime)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            host_id = await _register_host(
                ac,
                custom_settings,
                name="cap-node",
                agent_identity="cap-agent",
                total_vcpu=4,
                total_memory_mb=1024,
            )
            headers = await _register_and_login(ac, "release@example.com")

            # 1. Provisioning failure releases capacity
            runtime.inject_next_create_failure("starting")
            r_fail = await ac.post(
                "/api/v1/vms",
                headers={**headers, "Idempotency-Key": "rel-fail"},
                json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
            )
            assert r_fail.status_code == 202
            fail_id = r_fail.json()["id"]
            await _wait_vm_status(ac, fail_id, headers, {"stopped"})

            engine, session_factory = create_engine_and_sessionmaker(custom_settings)
            try:
                async with session_factory() as db:
                    host = await db.get(Host, UUID(host_id))
                    assert host is not None
                    assert host.reserved_vcpu == 0
                    assert host.reserved_memory_mb == 0
            finally:
                await engine.dispose()

            # 2. Normal create + delete releases capacity once
            r_ok = await ac.post(
                "/api/v1/vms",
                headers={**headers, "Idempotency-Key": "rel-ok"},
                json={"profile": "medium", "image": "python-slim-v1", "ttl_seconds": 300},
            )
            ok_id = r_ok.json()["id"]
            await _wait_vm_status(ac, ok_id, headers, {"ready"})

            await ac.delete(f"/api/v1/vms/{ok_id}", headers=headers)
            await _wait_vm_status(ac, ok_id, headers, {"stopped"})

            engine, session_factory = create_engine_and_sessionmaker(custom_settings)
            try:
                async with session_factory() as db:
                    # Extra release calls are strict no-ops
                    assert await release_vm_capacity(db, vm_id=UUID(ok_id)) is False
                    await db.commit()
                    host = await db.get(Host, UUID(host_id))
                    assert host is not None
                    assert host.reserved_vcpu == 0
                    assert host.reserved_memory_mb == 0
            finally:
                await engine.dispose()


async def test_expiry_reconciliation_workers_and_dashboard_summary(
    test_settings: Settings,
) -> None:
    """Expiry and reconciliation workers clean expired/orphaned VMs and repair drift."""
    custom_settings = test_settings.model_copy(
        update={
            "host_heartbeat_timeout_seconds": 20,
            "default_user_max_concurrent_vms": 4,
            "enable_background_workers": False,
        }
    )
    runtime = MockRuntimeAdapter(step_delay_seconds=0.005)
    app = create_app(custom_settings, runtime_adapter=runtime)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            host_id = await _register_host(
                ac,
                custom_settings,
                name="worker-node",
                agent_identity="worker-agent",
                total_vcpu=8,
                total_memory_mb=4096,
            )
            headers = await _register_and_login(ac, "worker@example.com")

            # Create VM 1 (will expire) and VM 2 (will be orphaned from runtime)
            r1 = await ac.post(
                "/api/v1/vms",
                headers={**headers, "Idempotency-Key": "exp-1"},
                json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
            )
            r2 = await ac.post(
                "/api/v1/vms",
                headers={**headers, "Idempotency-Key": "orph-2"},
                json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
            )
            vm1_id = r1.json()["id"]
            vm2_id = r2.json()["id"]
            await _wait_vm_status(ac, vm1_id, headers, {"ready"})
            await _wait_vm_status(ac, vm2_id, headers, {"ready"})

            # Check dashboard summary while VMs are ready
            summary = (await ac.get("/api/v1/dashboard/summary", headers=headers)).json()
            assert summary["active_vm_count"] == 2
            assert summary["total_vm_count"] == 2
            assert summary["provisioning_sample_count"] == 2
            assert summary["provisioning_latency_p50_ms"] is not None
            assert summary["is_simulated"] is True

            # Force vm1 expiration, orphan vm2 from MockRuntime, and inject host drift
            engine, session_factory = create_engine_and_sessionmaker(custom_settings)
            try:
                async with session_factory() as db:
                    past_req = datetime.now(UTC) - timedelta(seconds=60)
                    await db.execute(
                        update(Vm)
                        .where(Vm.id == UUID(vm1_id))
                        .values(
                            requested_at=past_req,
                            ready_at=past_req + timedelta(seconds=1),
                            expires_at=datetime.now(UTC) - timedelta(seconds=5),
                        )
                    )
                    await db.execute(
                        update(Vm).where(Vm.id == UUID(vm2_id)).values(updated_at=past_req)
                    )
                    await db.execute(
                        update(Host)
                        .where(Host.id == UUID(host_id))
                        .values(
                            reserved_vcpu=6,
                            last_heartbeat_at=datetime.now(UTC) - timedelta(seconds=60),
                        )
                    )
                    await db.commit()

                runtime._active_vms.pop(f"mock-{vm2_id}", None)

                expired = await expire_due_vms_once(session_factory, runtime)
                assert expired == 1

                rec = await reconcile_cluster_once(
                    session_factory,
                    runtime,
                    custom_settings,
                    orphan_grace_seconds=0.0,
                )
                assert rec["stale_hosts_marked"] == 1
                assert rec["orphaned_vms_cleaned"] == 1
                assert rec["drifted_hosts_repaired"] == 1

                async with session_factory() as db:
                    vm1 = await db.get(Vm, UUID(vm1_id))
                    vm2 = await db.get(Vm, UUID(vm2_id))
                    host = await db.get(Host, UUID(host_id))
                    assert vm1 is not None and vm1.status == "stopped"
                    assert vm2 is not None and vm2.status == "stopped"
                    assert host is not None
                    assert host.status == "offline"
                    assert host.reserved_vcpu == 0
                    assert host.reserved_memory_mb == 0
            finally:
                await engine.dispose()
