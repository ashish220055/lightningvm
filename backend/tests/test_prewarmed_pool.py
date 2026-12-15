"""Integration tests for prewarmed microVM pool warming, atomic checkout, and cleanup."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.config import Settings
from app.db.models.host import Host
from app.db.models.pool import PrewarmedVm
from app.db.models.vm import Vm
from app.integrations.mock_runtime import MockRuntimeAdapter
from app.main import create_app
from app.modules.pool.service import release_prewarmed_slot_capacity, replenish_pool_once
from app.modules.scheduler.workers import reconcile_cluster_once


async def _register_and_login(client: AsyncClient, email: str) -> dict[str, str]:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "strong-password-123"},
    )
    assert reg.status_code == 201
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "strong-password-123"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


async def test_prewarmed_pool_claim_execution_cleanup_and_cold_fallback(
    clean_state: None,
) -> None:
    """Warm slots reserve host capacity, claim instantly on POST /vms, execute, and clean up."""
    settings = Settings(
        environment="test",
        vm_runtime="mock",
        enable_background_workers=False,
        enable_prewarmed_pool=True,
        prewarmed_pool_size=2,
        prewarmed_pool_profile="small",
        prewarmed_pool_image="python-slim-v1",
        auth_rate_limit_per_minute=100,
        api_rate_limit_per_minute=500,
        default_user_max_concurrent_vms=5,
    )
    runtime = MockRuntimeAdapter(step_delay_seconds=0.02)
    app = create_app(settings=settings, runtime_adapter=runtime)

    async with app.router.lifespan_context(app):
        session_factory = app.state.db_session_factory
        warmed = await replenish_pool_once(session_factory, runtime, settings)
        assert warmed == 2
        assert len(runtime.active_vm_ids) == 2

        # Verify host reserved capacity reflects 2 * small (1 vCPU, 256 MB)
        async with session_factory() as db:
            host = await db.scalar(select(Host))
            assert host is not None
            assert host.reserved_vcpu == 2
            assert host.reserved_memory_mb == 512

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            headers = await _register_and_login(client, "pool-user@example.com")

            # Claim first prewarmed VM -> becomes ready immediately
            res1 = await client.post(
                "/api/v1/vms",
                headers={**headers, "Idempotency-Key": "pool-claim-1"},
                json={"profile": "small", "image": "python-slim-v1"},
            )
            assert res1.status_code == 202
            body1 = res1.json()
            assert body1["status"] == "ready"
            vm1_id = UUID(body1["id"])

            # Execute immediately against claimed prewarmed VM
            ex_res = await client.post(
                f"/api/v1/vms/{vm1_id}/executions",
                headers=headers,
                json={"command": "echo pool_ok", "timeout_seconds": 10},
            )
            assert ex_res.status_code == 202

            # Verify capacity did NOT double count (background replenish may also bring pool back)
            async with session_factory() as db:
                claimed = await db.scalar(
                    select(PrewarmedVm).where(PrewarmedVm.claimed_vm_id == vm1_id)
                )
                assert claimed is not None
                assert claimed.status == "claimed"
                assert claimed.capacity_reserved is False
                vm_row = await db.get(Vm, vm1_id)
                assert vm_row is not None
                assert vm_row.capacity_reserved is True

            # Claim second pool slot
            res2 = await client.post(
                "/api/v1/vms",
                headers={**headers, "Idempotency-Key": "pool-claim-2"},
                json={"profile": "small", "image": "python-slim-v1"},
            )
            assert res2.status_code == 202

            # Wait for background pool tasks, then drain remaining pool to test cold fallback
            if app.state.background_tasks:
                await asyncio.gather(*list(app.state.background_tasks), return_exceptions=True)

            async with session_factory() as db:
                stale_slots = list(
                    (
                        await db.scalars(select(PrewarmedVm).where(PrewarmedVm.status == "ready"))
                    ).all()
                )
                for slot in stale_slots:
                    slot.status = "retired"
                    await release_prewarmed_slot_capacity(db, slot_id=slot.id)
                await db.commit()

            res3 = await client.post(
                "/api/v1/vms",
                headers={**headers, "Idempotency-Key": "pool-miss-3"},
                json={"profile": "small", "image": "python-slim-v1"},
            )
            assert res3.status_code == 202
            assert res3.json()["status"] == "queued"

            if app.state.background_tasks:
                await asyncio.gather(*list(app.state.background_tasks), return_exceptions=True)

            # Wait for background provisioning of res3 and stop all user VMs
            for vid in (body1["id"], res2.json()["id"], res3.json()["id"]):
                del_res = await client.delete(f"/api/v1/vms/{vid}", headers=headers)
                assert del_res.status_code == 202

        # Mark host stale and run reconcile + pool retire -> capacity returns to 0
        async with session_factory() as db:
            host = await db.scalar(select(Host))
            assert host is not None
            host.last_heartbeat_at = datetime.now(UTC) - timedelta(seconds=120)
            await db.commit()

        await reconcile_cluster_once(session_factory, runtime, settings)
        await replenish_pool_once(session_factory, runtime, settings)

        async with session_factory() as db:
            host = await db.scalar(select(Host))
            assert host is not None
            assert host.reserved_vcpu == 0
            assert host.reserved_memory_mb == 0
