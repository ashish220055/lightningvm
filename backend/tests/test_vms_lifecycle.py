"""End-to-end Milestone 3 tests for VM lifecycle, idempotency, pagination, and MockRuntime."""

import asyncio
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.config import Settings
from app.db.models.audit import AuditLog
from app.db.session import create_engine_and_sessionmaker
from app.integrations.mock_runtime import MockRuntimeAdapter
from app.main import create_app

pytestmark = pytest.mark.usefixtures("clean_state")


async def _register_login_and_api_key(client: AsyncClient, email: str) -> tuple[str, str]:
    await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "StrongPassword123!"},
    )
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPassword123!"},
    )
    jwt_token = str(login.json()["access_token"])
    key_resp = await client.post(
        "/api/v1/api-keys",
        headers={"Authorization": f"Bearer {jwt_token}"},
        json={"name": "vm-test-key"},
    )
    return jwt_token, str(key_resp.json()["api_key"])


async def _wait_for_status(
    client: AsyncClient,
    vm_id: str,
    headers: dict[str, str],
    target_statuses: set[str],
    *,
    timeout_seconds: float = 3.0,
) -> dict:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    last_data: dict = {}
    while asyncio.get_running_loop().time() < deadline:
        resp = await client.get(f"/api/v1/vms/{vm_id}", headers=headers)
        assert resp.status_code == 200
        last_data = resp.json()
        if last_data["status"] in target_statuses:
            return last_data
        await asyncio.sleep(0.02)
    raise AssertionError(
        f"Timed out waiting for VM {vm_id} in {target_statuses}; last state: {last_data}"
    )


async def test_vm_create_lifecycle_events_and_delete_with_mock_runtime(
    client: AsyncClient,
    mock_runtime: MockRuntimeAdapter,
) -> None:
    """POST /vms returns 202 queued, reaches ready via MockRuntime, and stops cleanly."""
    _, api_key = await _register_login_and_api_key(client, "vmowner@example.com")
    headers = {"Authorization": f"Bearer {api_key}"}

    create_resp = await client.post(
        "/api/v1/vms",
        headers={**headers, "Idempotency-Key": "create-req-1"},
        json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 600},
    )
    assert create_resp.status_code == 202
    accepted = create_resp.json()
    vm_id = accepted["id"]
    assert accepted["status"] == "queued"
    assert accepted["status_url"] == f"/api/v1/vms/{vm_id}"
    assert accepted["runtime_mode"] == "mock"
    assert accepted["is_simulated"] is True

    ready_vm = await _wait_for_status(client, vm_id, headers, {"ready"})
    assert ready_vm["host_vm_id"] == f"mock-{vm_id}"
    assert ready_vm["provisioning_started_at"] is not None
    assert ready_vm["ready_at"] is not None
    assert f"mock-{vm_id}" in mock_runtime.active_vm_ids

    del_resp = await client.delete(f"/api/v1/vms/{vm_id}", headers=headers)
    assert del_resp.status_code == 202
    assert del_resp.json()["status"] in {"stopping", "stopped"}

    stopped_vm = await _wait_for_status(client, vm_id, headers, {"stopped"})
    assert stopped_vm["stopped_at"] is not None
    assert f"mock-{vm_id}" not in mock_runtime.active_vm_ids

    # Repeated delete is idempotent
    del_again = await client.delete(f"/api/v1/vms/{vm_id}", headers=headers)
    assert del_again.status_code == 202
    assert del_again.json()["status"] == "stopped"

    # Full lifecycle event timeline recorded
    events_resp = await client.get(f"/api/v1/vms/{vm_id}/events", headers=headers)
    assert events_resp.status_code == 200
    transitions = [(e["from_status"], e["to_status"]) for e in events_resp.json()]
    assert transitions == [
        (None, "queued"),
        ("queued", "provisioning"),
        ("provisioning", "starting"),
        ("starting", "ready"),
        ("ready", "stopping"),
        ("stopping", "stopped"),
    ]


async def test_idempotency_replay_and_conflict(client: AsyncClient) -> None:
    """Same Idempotency-Key replays original VM; different payload returns 409."""
    jwt_token, _ = await _register_login_and_api_key(client, "idem@example.com")
    headers = {"Authorization": f"Bearer {jwt_token}"}

    missing_hdr = await client.post(
        "/api/v1/vms",
        headers=headers,
        json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
    )
    assert missing_hdr.status_code == 400
    assert missing_hdr.json()["error"]["code"] == "MISSING_IDEMPOTENCY_KEY"

    first = await client.post(
        "/api/v1/vms",
        headers={**headers, "Idempotency-Key": "idem-key-1"},
        json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
    )
    assert first.status_code == 202
    first_id = first.json()["id"]

    replay = await client.post(
        "/api/v1/vms",
        headers={**headers, "Idempotency-Key": "idem-key-1"},
        json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
    )
    assert replay.status_code == 202
    assert replay.json()["id"] == first_id

    conflict = await client.post(
        "/api/v1/vms",
        headers={**headers, "Idempotency-Key": "idem-key-1"},
        json={"profile": "medium", "image": "python-slim-v1", "ttl_seconds": 300},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    await _wait_for_status(client, first_id, headers, {"ready"})


async def test_cross_user_vm_access_denied_and_audited(
    client: AsyncClient,
    test_settings: Settings,
) -> None:
    """User B cannot read, delete, or view events of User A's VM."""
    token_a, _ = await _register_login_and_api_key(client, "vma@example.com")
    token_b, _ = await _register_login_and_api_key(client, "vmb@example.com")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    create_resp = await client.post(
        "/api/v1/vms",
        headers={**headers_a, "Idempotency-Key": "owner-a-vm"},
        json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
    )
    vm_id = create_resp.json()["id"]
    await _wait_for_status(client, vm_id, headers_a, {"ready"})

    assert (await client.get(f"/api/v1/vms/{vm_id}", headers=headers_b)).status_code == 403
    assert (await client.delete(f"/api/v1/vms/{vm_id}", headers=headers_b)).status_code == 403
    assert (await client.get(f"/api/v1/vms/{vm_id}/events", headers=headers_b)).status_code == 403

    list_b = await client.get("/api/v1/vms", headers=headers_b)
    assert list_b.status_code == 200
    assert list_b.json()["items"] == []

    engine, session_factory = create_engine_and_sessionmaker(test_settings)
    try:
        async with session_factory() as db:
            denied = (
                await db.scalars(
                    select(AuditLog).where(
                        AuditLog.action == "vm.access_denied",
                        AuditLog.resource_id == UUID(vm_id),
                    )
                )
            ).all()
            assert len(denied) == 3
    finally:
        await engine.dispose()


async def test_vm_quota_and_cursor_pagination(test_settings: Settings) -> None:
    """POST /vms enforces concurrent VM quota and GET /vms paginates via cursor."""
    custom_settings = test_settings.model_copy(update={"default_user_max_concurrent_vms": 3})
    runtime = MockRuntimeAdapter(step_delay_seconds=0.005)
    app = create_app(custom_settings, runtime_adapter=runtime)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            token, _ = await _register_login_and_api_key(ac, "pager@example.com")
            headers = {"Authorization": f"Bearer {token}"}

            created_ids: list[str] = []
            for idx in range(3):
                resp = await ac.post(
                    "/api/v1/vms",
                    headers={**headers, "Idempotency-Key": f"page-vm-{idx}"},
                    json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
                )
                assert resp.status_code == 202
                created_ids.append(resp.json()["id"])

            over_quota = await ac.post(
                "/api/v1/vms",
                headers={**headers, "Idempotency-Key": "page-vm-over"},
                json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
            )
            assert over_quota.status_code == 429
            assert over_quota.json()["error"]["code"] == "VM_QUOTA_EXCEEDED"

            for vm_id in created_ids:
                await _wait_for_status(ac, vm_id, headers, {"ready"})

            page1 = (await ac.get("/api/v1/vms?limit=2", headers=headers)).json()
            assert len(page1["items"]) == 2
            assert page1["next_cursor"] is not None

            page2 = (
                await ac.get(f"/api/v1/vms?limit=2&cursor={page1['next_cursor']}", headers=headers)
            ).json()
            assert len(page2["items"]) == 1
            assert page2["next_cursor"] is None
            returned_ids = {item["id"] for item in page1["items"] + page2["items"]}
            assert returned_ids == set(created_ids)


async def test_provisioning_failure_and_stop_failure_cleanup_paths(
    test_settings: Settings,
) -> None:
    """Provisioning failure cleans up to stopped; stop failure allows retry cleanup."""
    runtime = MockRuntimeAdapter(step_delay_seconds=0.005)
    app = create_app(test_settings, runtime_adapter=runtime)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            token, _ = await _register_login_and_api_key(ac, "failpath@example.com")
            headers = {"Authorization": f"Bearer {token}"}

            # 1. Inject failure during boot ("starting") -> failed -> stopped
            runtime.inject_next_create_failure("starting")
            create1 = await ac.post(
                "/api/v1/vms",
                headers={**headers, "Idempotency-Key": "fail-boot-1"},
                json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
            )
            vm1_id = create1.json()["id"]

            vm1_final = await _wait_for_status(ac, vm1_id, headers, {"stopped"})
            assert vm1_final["failure_code"] == "MOCK_BOOT_FAILED"
            assert f"mock-{vm1_id}" not in runtime.active_vm_ids

            events1 = (await ac.get(f"/api/v1/vms/{vm1_id}/events", headers=headers)).json()
            assert [(e["from_status"], e["to_status"]) for e in events1] == [
                (None, "queued"),
                ("queued", "provisioning"),
                ("provisioning", "starting"),
                ("starting", "failed"),
                ("failed", "stopped"),
            ]

            # 2. Inject failure during stop -> failed, then clear and retry DELETE -> stopped
            create2 = await ac.post(
                "/api/v1/vms",
                headers={**headers, "Idempotency-Key": "fail-stop-2"},
                json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
            )
            vm2_id = create2.json()["id"]
            await _wait_for_status(ac, vm2_id, headers, {"ready"})

            runtime.inject_failure(UUID(vm2_id), "stopping")
            del_resp = await ac.delete(f"/api/v1/vms/{vm2_id}", headers=headers)
            assert del_resp.status_code == 202

            vm2_failed = await _wait_for_status(ac, vm2_id, headers, {"failed"})
            assert vm2_failed["failure_code"] == "MOCK_STOP_FAILED"

            runtime.clear_failure(UUID(vm2_id))
            retry_del = await ac.delete(f"/api/v1/vms/{vm2_id}", headers=headers)
            assert retry_del.status_code == 202

            vm2_stopped = await _wait_for_status(ac, vm2_id, headers, {"stopped"})
            assert vm2_stopped["stopped_at"] is not None
            assert runtime.active_vm_ids == set()
