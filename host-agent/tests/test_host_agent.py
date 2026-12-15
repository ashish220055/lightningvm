"""Unit and fake-process tests for the LightningVM Host Agent (runs without KVM)."""

import json
import sys
import tempfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import HostAgentSettings
from app.control_plane_client import ControlPlaneReporter
from app.firecracker import AgentOperationError, FirecrackerManager, _resolve_within
from app.main import create_agent_app
from tests.test_security_and_idempotency import InMemoryAsyncRedis, _signed_headers


def _setup_fake_images(images_dir: Path) -> None:
    images_dir.mkdir(parents=True, exist_ok=True)
    (images_dir / "vmlinux-6.1.155").write_bytes(b"fake-kernel")
    (images_dir / "python-slim-v1.ext4").write_bytes(b"fake-rootfs")
    manifest = {
        "images": [
            {
                "name": "python-slim-v1",
                "version": "1.0.0",
                "architecture": "x86_64",
                "kernel_path": "vmlinux-6.1.155",
                "rootfs_path": "python-slim-v1.ext4",
                "kernel_digest": "sha256:k1",
                "rootfs_digest": "sha256:r1",
            }
        ]
    }
    (images_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def _write_fake_firecracker_script(bin_dir: Path, *, crash: bool = False) -> Path:
    """Create a fake firecracker executable script speaking the vsock UDS protocol."""
    script = bin_dir / "fake_fc.py"
    if crash:
        script.write_text(
            "import sys\nprint('simulated crash', file=sys.stderr)\nsys.exit(1)\n",
            encoding="utf-8",
        )
    else:
        script.write_text(
            """import json
import signal
import socket
import sys
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("Firecracker v1.18.0-fake")
    sys.exit(0)

cfg_idx = args.index("--config-file") + 1
cfg = json.loads(Path(args[cfg_idx]).read_text())
vsock_path = cfg["vsock"]["uds_path"]
Path(vsock_path).unlink(missing_ok=True)

srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
srv.bind(vsock_path)
srv.listen(4)
srv.settimeout(0.2)

running = True
def _stop(_s, _f):
    global running
    running = False
signal.signal(signal.SIGTERM, _stop)
signal.signal(signal.SIGINT, _stop)

while running:
    try:
        conn, _ = srv.accept()
    except TimeoutError:
        continue
    line = conn.recv(256)
    if line.startswith(b"CONNECT "):
        conn.sendall(b"OK 10000\\n")
        req_raw = conn.recv(4096)
        req = json.loads(req_raw.decode("utf-8"))
        req_type = req.get("type")
        if req_type == "ping":
            conn.sendall(b'{"status":"ready","agent_version":"0.2.0"}\\n')
        elif req_type == "exec":
            cmd = req.get("command", "")
            if "sleep" in cmd:
                conn.sendall(
                    b'{"status":"timed_out","exit_code":null,"stdout":"",'
                    b'"stderr":"","duration_ms":50,"truncated":false}\\n'
                )
            else:
                conn.sendall(
                    b'{"status":"succeeded","exit_code":0,"stdout":"hello-vsock\\\\n",'
                    b'"stderr":"","duration_ms":5,"truncated":false}\\n'
                )
        elif req_type == "cancel":
            conn.sendall(b'{"status":"cancelled","found":true}\\n')
    conn.close()
srv.close()
""",
            encoding="utf-8",
        )

    wrapper = bin_dir / "firecracker"
    wrapper.write_text(
        f'#!/usr/bin/env bash\nexec {sys.executable} {script} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


def test_trusted_config_template_and_path_traversal_blocked(tmp_path: Path) -> None:
    """Config builder omits host mounts/networks and blocks path traversal."""
    images_dir = tmp_path / "images"
    _setup_fake_images(images_dir)

    with pytest.raises(AgentOperationError) as exc:
        _resolve_within(images_dir, "../../etc/passwd")
    assert exc.value.code == "INVALID_IMAGE_PATH"

    cfg = FirecrackerManager.build_firecracker_config(
        kernel_path=images_dir / "vmlinux-6.1.155",
        rootfs_copy_path=tmp_path / "ws" / "rootfs.ext4",
        vsock_path=tmp_path / "ws" / "vsock.sock",
        guest_cid=42,
        vcpu=1,
        memory_mb=256,
    )
    assert "network-interfaces" not in cfg
    assert len(cfg["drives"]) == 1
    assert cfg["drives"][0]["is_root_device"] is True
    assert cfg["vsock"]["guest_cid"] == 42


def test_allowlist_and_auth_enforcement(tmp_path: Path) -> None:
    """Host Agent enforces bearer token auth and local profile/image allowlists."""
    images_dir = tmp_path / "images"
    _setup_fake_images(images_dir)
    settings = HostAgentSettings(
        enable_control_plane_sync=False,
        shared_token="top-secret-agent-token",
        hmac_secret="agent-hmac-secret-32-chars-minimum!!",
        images_dir=images_dir,
        workspaces_dir=tmp_path / "workspaces",
        firecracker_bin=tmp_path / "missing-fc",
        require_replay_protection=True,
    )
    app = create_agent_app(settings, redis_client=InMemoryAsyncRedis())

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/metrics").status_code == 200
        assert client.get("/vms").status_code == 401
        assert client.get("/vms", headers={"Authorization": "Bearer wrong"}).status_code == 401

        bad_profile_body = json.dumps(
            {
                "vm_id": "vm-1",
                "request_id": "r1",
                "profile_name": "arbitrary-huge",
                "vcpu": 32,
                "memory_mb": 65536,
                "disk_mb": 10000,
                "image_name": "python-slim-v1",
                "image_version": "1.0.0",
                "kernel_digest": "sha256:k1",
                "rootfs_digest": "sha256:r1",
            }
        ).encode("utf-8")
        bad_profile = client.post(
            "/vms",
            content=bad_profile_body,
            headers=_signed_headers(
                method="POST",
                path="/vms",
                body=bad_profile_body,
                bearer_token="top-secret-agent-token",
            ),
        )
        assert bad_profile.status_code == 400
        assert bad_profile.json()["error"]["code"] == "PROFILE_NOT_ALLOWLISTED"

        bad_image_body = json.dumps(
            {
                "vm_id": "vm-1",
                "request_id": "r2",
                "profile_name": "small",
                "vcpu": 1,
                "memory_mb": 256,
                "disk_mb": 512,
                "image_name": "/etc/passwd",
                "image_version": "1.0",
                "kernel_digest": "sha256:k1",
                "rootfs_digest": "sha256:r1",
            }
        ).encode("utf-8")
        bad_image = client.post(
            "/vms",
            content=bad_image_body,
            headers=_signed_headers(
                method="POST",
                path="/vms",
                body=bad_image_body,
                bearer_token="top-secret-agent-token",
            ),
        )
        assert bad_image.status_code == 400
        assert bad_image.json()["error"]["code"] == "IMAGE_NOT_ALLOWLISTED"


@pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets/bash scripts require Linux/WSL")
def test_fake_firecracker_lifecycle_crash_and_reconciliation() -> None:
    """Exercises create -> vsock readiness -> stop, crash cleanup, and startup reconciliation."""
    with tempfile.TemporaryDirectory(prefix="lvm-ha-") as raw_root:
        fake_root = Path(raw_root)
        images_dir = fake_root / "img"
        workspaces_dir = fake_root / "ws"
        bin_dir = fake_root / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        _setup_fake_images(images_dir)
        fc_bin = _write_fake_firecracker_script(bin_dir, crash=False)

        settings = HostAgentSettings(
            enable_control_plane_sync=False,
            shared_token="agent-token",
            hmac_secret="agent-hmac-secret-32-chars-minimum!!",
            images_dir=images_dir,
            workspaces_dir=workspaces_dir,
            firecracker_bin=fc_bin,
            guest_ready_timeout_seconds=3.0,
            require_replay_protection=True,
        )

        # Seed an orphaned workspace directory before startup
        orphan = workspaces_dir / "fc-orphan-999"
        orphan.mkdir(parents=True)
        (orphan / "metadata.json").write_text(
            json.dumps({"vm_id": "orphan-999", "host_vm_id": "fc-orphan-999", "pid": 999999}),
            encoding="utf-8",
        )

        app = create_agent_app(settings, redis_client=InMemoryAsyncRedis())
        with TestClient(app) as client:
            # Orphan cleaned up on startup
            assert not orphan.exists()

            create_body = json.dumps(
                {
                    "vm_id": "11111111-1111-4111-8111-111111111111",
                    "request_id": "req-1",
                    "profile_name": "small",
                    "vcpu": 1,
                    "memory_mb": 256,
                    "disk_mb": 512,
                    "image_name": "python-slim-v1",
                    "image_version": "1.0.0",
                    "kernel_digest": "sha256:k1",
                    "rootfs_digest": "sha256:r1",
                }
            ).encode("utf-8")
            create_resp = client.post(
                "/vms",
                content=create_body,
                headers=_signed_headers(
                    method="POST", path="/vms", body=create_body, bearer_token="agent-token"
                ),
            )
            assert create_resp.status_code == 201, create_resp.text
            host_vm_id = create_resp.json()["host_vm_id"]
            assert (workspaces_dir / host_vm_id).is_dir()

            listed = client.get(
                "/vms",
                headers=_signed_headers(method="GET", path="/vms", bearer_token="agent-token"),
            ).json()
            assert len(listed) == 1
            assert listed[0]["host_vm_id"] == host_vm_id

            exec_body = json.dumps(
                {
                    "execution_id": "exec-1",
                    "command": "echo hello-vsock",
                    "timeout_seconds": 5,
                    "max_output_bytes": 4096,
                }
            ).encode("utf-8")
            exec_path = f"/vms/{host_vm_id}/executions"
            exec_resp = client.post(
                exec_path,
                content=exec_body,
                headers=_signed_headers(
                    method="POST", path=exec_path, body=exec_body, bearer_token="agent-token"
                ),
            )
            assert exec_resp.status_code == 200
            assert exec_resp.json()["stdout"] == "hello-vsock\n"

            cancel_path = f"/vms/{host_vm_id}/executions/exec-1/cancel"
            cancel_resp = client.post(
                cancel_path,
                headers=_signed_headers(
                    method="POST", path=cancel_path, bearer_token="agent-token"
                ),
            )
            assert cancel_resp.status_code == 200
            assert cancel_resp.json()["found"] is True

            del_path = f"/vms/{host_vm_id}"
            del_resp = client.delete(
                del_path,
                headers=_signed_headers(method="DELETE", path=del_path, bearer_token="agent-token"),
            )
            assert del_resp.status_code == 200
            assert del_resp.json()["cleaned_up"] is True
            assert not (workspaces_dir / host_vm_id).exists()

        # Crash scenario leaves zero workspace residue
        crash_bin = _write_fake_firecracker_script(bin_dir, crash=True)
        crash_settings = HostAgentSettings(
            enable_control_plane_sync=False,
            shared_token="agent-token",
            hmac_secret="agent-hmac-secret-32-chars-minimum!!",
            images_dir=images_dir,
            workspaces_dir=workspaces_dir,
            firecracker_bin=crash_bin,
            guest_ready_timeout_seconds=2.0,
            require_replay_protection=True,
        )
        with TestClient(
            create_agent_app(crash_settings, redis_client=InMemoryAsyncRedis())
        ) as client:
            crash_body = json.dumps(
                {
                    "vm_id": "22222222-2222-4222-8222-222222222222",
                    "request_id": "req-crash",
                    "profile_name": "small",
                    "vcpu": 1,
                    "memory_mb": 256,
                    "disk_mb": 512,
                    "image_name": "python-slim-v1",
                    "image_version": "1.0.0",
                    "kernel_digest": "sha256:k1",
                    "rootfs_digest": "sha256:r1",
                }
            ).encode("utf-8")
            fail_resp = client.post(
                "/vms",
                content=crash_body,
                headers=_signed_headers(
                    method="POST", path="/vms", body=crash_body, bearer_token="agent-token"
                ),
            )
            assert fail_resp.status_code == 500
            assert fail_resp.json()["error"]["code"] == "FIRECRACKER_EXITED"
            vm_dirs = [
                p for p in workspaces_dir.iterdir() if not p.name.startswith("host_agent_state.db")
            ]
            assert vm_dirs == []


async def test_reporter_register_and_reconcile_calls_control_plane(tmp_path: Path) -> None:
    """ControlPlaneReporter registers host and submits active VM inventory."""
    calls: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, json.loads(request.content.decode())))
        if request.url.path == "/internal/hosts/register":
            return httpx.Response(
                200,
                json={
                    "host_id": "33333333-3333-4333-8333-333333333333",
                    "name": "node-1",
                    "agent_identity": "agent-1",
                    "status": "online",
                    "heartbeat_interval_seconds": 10,
                },
            )
        return httpx.Response(
            200,
            json={
                "host_id": "33333333-3333-4333-8333-333333333333",
                "reconciled_missing_vm_ids": [],
            },
        )

    settings = HostAgentSettings(
        enable_control_plane_sync=False,
        shared_token="agent-token",
        images_dir=tmp_path / "images",
        workspaces_dir=tmp_path / "ws",
    )
    manager = FirecrackerManager(settings)
    reporter = ControlPlaneReporter(
        settings,
        manager,
        transport=httpx.MockTransport(handler),
    )

    host_id = await reporter.register_and_reconcile(["fc-1"])
    assert str(host_id) == "33333333-3333-4333-8333-333333333333"
    assert calls[0][0] == "/internal/hosts/register"
    assert calls[1][0] == "/internal/hosts/33333333-3333-4333-8333-333333333333/reconcile"
    assert calls[1][1] == {"active_host_vm_ids": ["fc-1"]}


async def test_vsock_request_handles_truncated_64kib_json_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_vsock_request reads 64+ KiB JSON lines without hitting StreamReader's 64 KiB cap."""
    import asyncio

    sock_path = tmp_path / "vsock.sock"
    big_stdout = "X" * 65536
    response_line = (
        json.dumps(
            {
                "status": "succeeded",
                "exit_code": 0,
                "stdout": big_stdout,
                "stderr": "",
                "duration_ms": 12,
                "truncated": True,
            }
        )
        + "\n"
    ).encode("utf-8")

    settings = HostAgentSettings(
        enable_control_plane_sync=False,
        shared_token="agent-token",
        images_dir=tmp_path / "images",
        workspaces_dir=tmp_path / "ws",
    )
    manager = FirecrackerManager(settings)

    if hasattr(asyncio, "start_unix_server"):

        async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await reader.readline()  # CONNECT 5050
            writer.write(b"OK 1073741824\n")
            await writer.drain()
            await reader.readline()  # JSON exec request
            writer.write(response_line)
            await writer.drain()
            writer.close()

        server = await asyncio.start_unix_server(handle_client, path=str(sock_path))
        try:
            data = await manager._vsock_request(sock_path, {"type": "exec", "execution_id": "e1"})
        finally:
            server.close()
            await server.wait_closed()
    else:
        # Windows fallback: use real asyncio.StreamReader with the forwarded limit.
        async def fake_open_unix_connection(_path: str, *, limit: int = 65536):  # type: ignore[no-untyped-def]
            reader = asyncio.StreamReader(limit=limit)
            reader.feed_data(b"OK 1073741824\n")
            reader.feed_data(response_line)
            reader.feed_eof()

            class _DummyWriter:
                def write(self, _data: bytes) -> None:
                    pass

                async def drain(self) -> None:
                    pass

                def close(self) -> None:
                    pass

                async def wait_closed(self) -> None:
                    pass

            return reader, _DummyWriter()

        monkeypatch.setattr(
            asyncio, "open_unix_connection", fake_open_unix_connection, raising=False
        )
        data = await manager._vsock_request(sock_path, {"type": "exec", "execution_id": "e1"})

    assert data["status"] == "succeeded"
    assert data["truncated"] is True
    assert len(data["stdout"]) == 65536
