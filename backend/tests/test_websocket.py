"""Tests for authenticated WebSocket VM lifecycle stream and execution history listing."""

import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core.config import Settings
from app.integrations.mock_runtime import MockRuntimeAdapter
from app.main import create_app

pytestmark = pytest.mark.usefixtures("clean_state")


def test_websocket_rejects_unauthenticated_and_streams_user_vm_events(
    test_settings: Settings,
) -> None:
    """WebSocket rejects bad tokens (1008) and streams only the caller's VM lifecycle updates."""
    custom_settings = test_settings.model_copy(update={"enable_background_workers": False})
    app = create_app(custom_settings, runtime_adapter=MockRuntimeAdapter(step_delay_seconds=0.01))

    with TestClient(app) as client:
        # 1. Missing / invalid token rejected with 1008
        with (
            pytest.raises(WebSocketDisconnect) as exc_missing,
            client.websocket_connect("/api/v1/ws/vms"),
        ):
            pass
        assert exc_missing.value.code == 1008

        with (
            pytest.raises(WebSocketDisconnect) as exc_bad,
            client.websocket_connect("/api/v1/ws/vms?token=invalid.jwt.token"),
        ):
            pass
        assert exc_bad.value.code == 1008

        # 2. Register two users
        client.post(
            "/api/v1/auth/register",
            json={"email": "wsa@example.com", "password": "StrongPassword123!"},
        )
        token_a = client.post(
            "/api/v1/auth/login",
            json={"email": "wsa@example.com", "password": "StrongPassword123!"},
        ).json()["access_token"]

        client.post(
            "/api/v1/auth/register",
            json={"email": "wsb@example.com", "password": "StrongPassword123!"},
        )
        token_b = client.post(
            "/api/v1/auth/login",
            json={"email": "wsb@example.com", "password": "StrongPassword123!"},
        ).json()["access_token"]

        with (
            client.websocket_connect(f"/api/v1/ws/vms?token={token_a}") as ws_a,
            client.websocket_connect(f"/api/v1/ws/vms?token={token_b}") as ws_b,
        ):
            conn_a = json.loads(ws_a.receive_text())
            conn_b = json.loads(ws_b.receive_text())
            assert conn_a["type"] == "connected"
            assert conn_b["type"] == "connected"

            ws_a.send_text("ping")
            assert json.loads(ws_a.receive_text()) == {"type": "pong"}

            # Create VM as User A -> User A receives queued -> provisioning -> starting -> ready
            create_resp = client.post(
                "/api/v1/vms",
                headers={
                    "Authorization": f"Bearer {token_a}",
                    "Idempotency-Key": "ws-vm-a",
                },
                json={"profile": "small", "image": "python-slim-v1", "ttl_seconds": 300},
            )
            assert create_resp.status_code == 202
            vm_a_id = create_resp.json()["id"]

            seen_statuses: list[str] = []
            for _ in range(10):
                msg = json.loads(ws_a.receive_text())
                if msg.get("type") == "vm.status_changed" and msg.get("vm_id") == vm_a_id:
                    seen_statuses.append(str(msg["status"]))
                    if msg["status"] == "ready":
                        break
            assert "queued" in seen_statuses
            assert "ready" in seen_statuses

            # Verify User B stays isolated (ping returns pong directly, no User A event)
            ws_b.send_text("ping")
            assert json.loads(ws_b.receive_text()) == {"type": "pong"}

            # Also verify execution history list endpoint
            exec_resp = client.post(
                f"/api/v1/vms/{vm_a_id}/executions",
                headers={"Authorization": f"Bearer {token_a}"},
                json={"command": 'python3 -c "print(1 + 1)"', "timeout_seconds": 5},
            )
            assert exec_resp.status_code == 202

            hist_a = client.get(
                f"/api/v1/vms/{vm_a_id}/executions",
                headers={"Authorization": f"Bearer {token_a}"},
            )
            assert hist_a.status_code == 200
            assert len(hist_a.json()) == 1

            hist_b = client.get(
                f"/api/v1/vms/{vm_a_id}/executions",
                headers={"Authorization": f"Bearer {token_b}"},
            )
            assert hist_b.status_code == 403
