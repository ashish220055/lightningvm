"""Tests for bounded guest command execution, timeouts, cancellation, truncation, and ownership."""

import asyncio
from uuid import UUID

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.integrations.firecracker_runtime import FirecrackerRuntimeAdapter
from app.integrations.host_agent_client import HostAgentClient
from app.integrations.mock_runtime import MockRuntimeAdapter
from app.integrations.vm_runtime import RuntimeCancelRequest, RuntimeExecuteRequest
from app.main import create_app

pytestmark = pytest.mark.usefixtures("clean_state")


async def _setup_user_and_ready_vm(
    client: AsyncClient,
    email: str,
    idem_key: str,
) -> tuple[dict[str, str], str]:
    await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "StrongPassword123!"},
    )
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPassword123!"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    vm_resp = await client.post(
        "/api/v1/vms",
        headers={**headers, "Idempotency-Key": idem_key},
        json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 600},
    )
    assert vm_resp.status_code == 202
    vm_id = vm_resp.json()["id"]

    for _ in range(100):
        detail = await client.get(f"/api/v1/vms/{vm_id}", headers=headers)
        if detail.json()["status"] == "ready":
            return headers, vm_id
        await asyncio.sleep(0.02)
    raise AssertionError("Timed out waiting for mock VM ready")


async def _wait_for_execution(
    client: AsyncClient,
    exec_id: str,
    headers: dict[str, str],
    target_statuses: set[str] | None = None,
) -> dict:
    wanted = target_statuses or {"succeeded", "failed", "timed_out", "cancelled"}
    for _ in range(150):
        resp = await client.get(f"/api/v1/executions/{exec_id}", headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        if data["status"] in wanted:
            return data
        await asyncio.sleep(0.02)
    raise AssertionError(f"Timed out waiting for execution {exec_id}")


async def test_execution_success_nonzero_exit_and_timeout(client: AsyncClient) -> None:
    """Executions support success, non-zero exit codes, and bounded timeouts."""
    headers, vm_id = await _setup_user_and_ready_vm(client, "exec1@example.com", "exec-vm-1")

    # 1. Success
    ok_resp = await client.post(
        f"/api/v1/vms/{vm_id}/executions",
        headers=headers,
        json={"command": 'python3 -c "print(1 + 1)"', "timeout_seconds": 10},
    )
    assert ok_resp.status_code == 202
    assert ok_resp.json()["status_url"] == f"/api/v1/executions/{ok_resp.json()['id']}"
    ok_done = await _wait_for_execution(client, ok_resp.json()["id"], headers)
    assert ok_done["status"] == "succeeded"
    assert ok_done["exit_code"] == 0
    assert ok_done["stdout"] == "2\n"
    assert ok_done["duration_ms"] >= 0
    assert ok_done["is_simulated"] is True

    # 2. Non-zero exit
    fail_resp = await client.post(
        f"/api/v1/vms/{vm_id}/executions",
        headers=headers,
        json={"command": "exit 7", "timeout_seconds": 5},
    )
    assert fail_resp.status_code == 202
    fail_done = await _wait_for_execution(client, fail_resp.json()["id"], headers)
    assert fail_done["status"] == "failed"
    assert fail_done["exit_code"] == 7
    assert "7" in (fail_done["stderr"] or "")

    # 3. Timeout
    to_resp = await client.post(
        f"/api/v1/vms/{vm_id}/executions",
        headers=headers,
        json={"command": "sleep 5", "timeout_seconds": 1},
    )
    assert to_resp.status_code == 202
    to_done = await _wait_for_execution(client, to_resp.json()["id"], headers)
    assert to_done["status"] == "timed_out"
    assert to_done["exit_code"] is None


async def test_execution_limits_truncation_and_cancel(test_settings: Settings) -> None:
    """Enforces command byte size, profile max timeout, output truncation, and cancellation."""
    bounded_settings = test_settings.model_copy(
        update={
            "max_execution_command_bytes": 128,
            "max_execution_output_bytes": 512,
        }
    )
    runtime = MockRuntimeAdapter(step_delay_seconds=0.005)
    app = create_app(bounded_settings, runtime_adapter=runtime)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            headers, vm_id = await _setup_user_and_ready_vm(ac, "bounds@example.com", "bounds-vm")

            # Oversized command rejected
            too_big = await ac.post(
                f"/api/v1/vms/{vm_id}/executions",
                headers=headers,
                json={"command": "echo " + ("A" * 200), "timeout_seconds": 5},
            )
            assert too_big.status_code == 413
            assert too_big.json()["error"]["code"] == "COMMAND_TOO_LARGE"

            # Timeout exceeding small profile limit (30s) rejected
            bad_to = await ac.post(
                f"/api/v1/vms/{vm_id}/executions",
                headers=headers,
                json={"command": "echo hi", "timeout_seconds": 999},
            )
            assert bad_to.status_code == 422
            assert bad_to.json()["error"]["code"] == "INVALID_EXECUTION_TIMEOUT"

            # Output truncated at max_execution_output_bytes
            big_out = await ac.post(
                f"/api/v1/vms/{vm_id}/executions",
                headers=headers,
                json={"command": "BIG_OUTPUT", "timeout_seconds": 5},
            )
            assert big_out.status_code == 202
            big_done = await _wait_for_execution(ac, big_out.json()["id"], headers)
            assert big_done["status"] == "succeeded"
            assert len((big_done["stdout"] or "").encode("utf-8")) <= 512

            # Cancel an in-flight execution
            long_exec = await ac.post(
                f"/api/v1/vms/{vm_id}/executions",
                headers=headers,
                json={"command": "sleep 10", "timeout_seconds": 20},
            )
            exec_id = long_exec.json()["id"]
            await _wait_for_execution(ac, exec_id, headers, {"running", "queued"})

            cancel_resp = await ac.post(
                f"/api/v1/executions/{exec_id}/cancel",
                headers=headers,
            )
            assert cancel_resp.status_code == 202
            assert cancel_resp.json()["status"] == "cancelled"


async def test_execution_vm_stopped_unavailable_and_cross_user_denied(
    client: AsyncClient,
    mock_runtime: MockRuntimeAdapter,
) -> None:
    """Rejects non-ready VMs, handles unavailable guest agent, and blocks cross-user access."""
    headers_a, vm_a = await _setup_user_and_ready_vm(client, "execa@example.com", "vm-a")
    headers_b, _ = await _setup_user_and_ready_vm(client, "execb@example.com", "vm-b")

    # Cross-user submit denied
    cross_submit = await client.post(
        f"/api/v1/vms/{vm_a}/executions",
        headers=headers_b,
        json={"command": "echo hack", "timeout_seconds": 5},
    )
    assert cross_submit.status_code == 403

    # Guest agent unavailable -> execution fails cleanly
    mock_runtime.set_guest_agent_unavailable(UUID(vm_a), True)
    unavail_resp = await client.post(
        f"/api/v1/vms/{vm_a}/executions",
        headers=headers_a,
        json={"command": "echo hi", "timeout_seconds": 5},
    )
    assert unavail_resp.status_code == 202
    unavail_id = unavail_resp.json()["id"]
    unavail_done = await _wait_for_execution(client, unavail_id, headers_a)
    assert unavail_done["status"] == "failed"
    assert "unavailable" in (unavail_done["stderr"] or "").lower()

    # Cross-user read & cancel denied
    assert (
        await client.get(f"/api/v1/executions/{unavail_id}", headers=headers_b)
    ).status_code == 403
    assert (
        await client.post(f"/api/v1/executions/{unavail_id}/cancel", headers=headers_b)
    ).status_code == 403

    # Stopped VM cannot accept executions
    mock_runtime.set_guest_agent_unavailable(UUID(vm_a), False)
    await client.delete(f"/api/v1/vms/{vm_a}", headers=headers_a)
    for _ in range(100):
        st = (await client.get(f"/api/v1/vms/{vm_a}", headers=headers_a)).json()["status"]
        if st == "stopped":
            break
        await asyncio.sleep(0.02)

    stopped_exec = await client.post(
        f"/api/v1/vms/{vm_a}/executions",
        headers=headers_a,
        json={"command": "echo nope", "timeout_seconds": 5},
    )
    assert stopped_exec.status_code == 409
    assert stopped_exec.json()["error"]["code"] == "VM_NOT_READY"


async def test_firecracker_runtime_adapter_execute_and_cancel() -> None:
    """FirecrackerRuntimeAdapter forwards bounded execution and cancel calls to Host Agent."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/vms/fc-1/executions":
            return httpx.Response(
                200,
                json={
                    "status": "succeeded",
                    "exit_code": 0,
                    "stdout": "2\n",
                    "stderr": "",
                    "duration_ms": 14,
                    "truncated": False,
                },
            )
        if request.url.path == "/vms/fc-1/executions/00000000-0000-0000-0000-000000000099/cancel":
            return httpx.Response(200, json={"status": "cancelled", "found": True})
        return httpx.Response(404)

    adapter = FirecrackerRuntimeAdapter(
        HostAgentClient(
            base_url="http://agent.internal",
            shared_token="tok",
            transport=httpx.MockTransport(handler),
        )
    )
    res = await adapter.execute_command(
        RuntimeExecuteRequest(
            vm_id=UUID("00000000-0000-0000-0000-000000000001"),
            host_vm_id="fc-1",
            execution_id=UUID("00000000-0000-0000-0000-000000000099"),
            command='python3 -c "print(1 + 1)"',
            timeout_seconds=10,
            max_output_bytes=65536,
            request_id="r1",
        )
    )
    assert res.status == "succeeded"
    assert res.stdout == "2\n"
    assert res.is_simulated is False

    cancel_res = await adapter.cancel_execution(
        RuntimeCancelRequest(
            vm_id=UUID("00000000-0000-0000-0000-000000000001"),
            host_vm_id="fc-1",
            execution_id=UUID("00000000-0000-0000-0000-000000000099"),
            request_id="r2",
        )
    )
    assert cancel_res.cancelled is True
