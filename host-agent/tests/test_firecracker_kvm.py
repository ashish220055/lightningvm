"""Real Firecracker + KVM integration tests (runs on Linux/WSL2 hosts with /dev/kvm)."""

import json
import os
import tempfile
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import HostAgentSettings
from app.kvm import probe_kvm_capabilities
from app.main import create_agent_app
from tests.test_security_and_idempotency import InMemoryAsyncRedis, _signed_headers

pytestmark = pytest.mark.kvm


def _signed_post(client: TestClient, path: str, payload: dict, token: str):
    raw = json.dumps(payload).encode("utf-8")
    return client.post(
        path,
        content=raw,
        headers=_signed_headers(method="POST", path=path, body=raw, bearer_token=token),
    )


def _signed_get(client: TestClient, path: str, token: str):
    return client.get(
        path,
        headers=_signed_headers(method="GET", path=path, bearer_token=token),
    )


def _signed_delete(client: TestClient, path: str, token: str):
    return client.delete(
        path,
        headers=_signed_headers(method="DELETE", path=path, bearer_token=token),
    )


def _resolve_kvm_paths() -> tuple[Path, Path]:
    fc_candidates = [
        Path(os.environ.get("LIGHTNINGVM_AGENT_FIRECRACKER_BIN", "")),
        Path("/usr/local/bin/firecracker"),
        Path.home() / ".local/bin/firecracker",
    ]
    fc_bin = next(
        (p for p in fc_candidates if str(p) and p.is_file()),
        Path("/usr/local/bin/firecracker"),
    )

    img_candidates = [
        Path(os.environ.get("LIGHTNINGVM_AGENT_IMAGES_DIR", "")),
        Path("/var/lib/lightningvm/images"),
        Path.home() / ".local/share/lightningvm/images",
    ]
    img_dir = next(
        (p for p in img_candidates if str(p) and (p / "manifest.json").is_file()),
        Path("/var/lib/lightningvm/images"),
    )
    return fc_bin, img_dir


def test_real_firecracker_boot_readiness_and_repeated_cleanup() -> None:
    """Boot real Firecracker microVMs, verify vsock readiness, and ensure zero leaks."""
    fc_bin, images_dir = _resolve_kvm_paths()
    caps = probe_kvm_capabilities(fc_bin)
    if not caps.is_ready:
        pytest.skip(
            f"KVM/Firecracker prerequisites unavailable (kvm_rw={caps.kvm_rw}, "
            f"vsock_rw={caps.vsock_rw}, fc={caps.firecracker_exists})"
        )
    if not (images_dir / "manifest.json").is_file():
        pytest.skip(f"Built guest image manifest not found at {images_dir / 'manifest.json'}")

    manifest = json.loads((images_dir / "manifest.json").read_text(encoding="utf-8"))
    image_entry = manifest["images"][0]

    with tempfile.TemporaryDirectory(prefix="lvm-kvm-") as raw_dir:
        workspaces_dir = Path(raw_dir) / "ws"
        settings = HostAgentSettings(
            enable_control_plane_sync=False,
            shared_token="kvm-test-token",
            hmac_secret="agent-hmac-secret-32-chars-minimum!!",
            firecracker_bin=fc_bin,
            images_dir=images_dir,
            workspaces_dir=workspaces_dir,
            guest_ready_timeout_seconds=15.0,
            require_manifest_digest_match=True,
            require_replay_protection=True,
        )

        token = "kvm-test-token"
        with TestClient(create_agent_app(settings, redis_client=InMemoryAsyncRedis())) as client:
            health = client.get("/health").json()
            assert health["status"] == "ready"
            assert health["kvm_available"] is True

            for _ in range(3):
                vm_id = str(uuid4())
                create_resp = _signed_post(
                    client,
                    "/vms",
                    {
                        "vm_id": vm_id,
                        "request_id": f"kvm-{vm_id}",
                        "profile_name": "small",
                        "vcpu": 1,
                        "memory_mb": 256,
                        "disk_mb": 512,
                        "image_name": image_entry["name"],
                        "image_version": image_entry["version"],
                        "kernel_digest": image_entry["kernel_digest"],
                        "rootfs_digest": image_entry["rootfs_digest"],
                    },
                    token,
                )
                assert create_resp.status_code == 201, create_resp.text
                body = create_resp.json()
                assert body["is_simulated"] is False
                assert body["runtime_mode"] == "firecracker"
                host_vm_id = body["host_vm_id"]

                active = _signed_get(client, "/vms", token).json()
                assert any(item["host_vm_id"] == host_vm_id for item in active)

                del_resp = _signed_delete(client, f"/vms/{host_vm_id}", token)
                assert del_resp.status_code == 200
                assert del_resp.json()["cleaned_up"] is True
                assert not (workspaces_dir / host_vm_id).exists()

            # Real bounded command execution inside a live Firecracker microVM
            exec_vm_id = str(uuid4())
            boot_resp = _signed_post(
                client,
                "/vms",
                {
                    "vm_id": exec_vm_id,
                    "request_id": f"kvm-exec-{exec_vm_id}",
                    "profile_name": "small",
                    "vcpu": 1,
                    "memory_mb": 256,
                    "disk_mb": 512,
                    "image_name": image_entry["name"],
                    "image_version": image_entry["version"],
                    "kernel_digest": image_entry["kernel_digest"],
                    "rootfs_digest": image_entry["rootfs_digest"],
                },
                token,
            )
            assert boot_resp.status_code == 201, boot_resp.text
            exec_host_vm_id = boot_resp.json()["host_vm_id"]

            try:
                ok_exec = _signed_post(
                    client,
                    f"/vms/{exec_host_vm_id}/executions",
                    {
                        "execution_id": str(uuid4()),
                        "command": 'python3 -c "print(1 + 1)"',
                        "timeout_seconds": 10,
                        "max_output_bytes": 4096,
                    },
                    token,
                )
                assert ok_exec.status_code == 200, ok_exec.text
                assert ok_exec.json()["status"] == "succeeded"
                assert ok_exec.json()["exit_code"] == 0
                assert ok_exec.json()["stdout"] == "2\n"

                err_cmd = "python3 -c \"import sys; sys.stderr.write('oops\\n'); sys.exit(3)\""
                err_exec = _signed_post(
                    client,
                    f"/vms/{exec_host_vm_id}/executions",
                    {
                        "execution_id": str(uuid4()),
                        "command": err_cmd,
                        "timeout_seconds": 10,
                        "max_output_bytes": 4096,
                    },
                    token,
                )
                assert err_exec.status_code == 200
                assert err_exec.json()["status"] == "failed"
                assert err_exec.json()["exit_code"] == 3
                assert err_exec.json()["stderr"] == "oops\n"

                to_exec = _signed_post(
                    client,
                    f"/vms/{exec_host_vm_id}/executions",
                    {
                        "execution_id": str(uuid4()),
                        "command": "sleep 5",
                        "timeout_seconds": 1,
                        "max_output_bytes": 4096,
                    },
                    token,
                )
                assert to_exec.status_code == 200
                assert to_exec.json()["status"] == "timed_out"
                assert to_exec.json()["exit_code"] is None

                trunc_exec = _signed_post(
                    client,
                    f"/vms/{exec_host_vm_id}/executions",
                    {
                        "execution_id": str(uuid4()),
                        "command": "python3 -c \"print('A' * 5000)\"",
                        "timeout_seconds": 10,
                        "max_output_bytes": 512,
                    },
                    token,
                )
                assert trunc_exec.status_code == 200
                assert trunc_exec.json()["truncated"] is True
                assert len(trunc_exec.json()["stdout"].encode("utf-8")) <= 512
            finally:
                _signed_delete(client, f"/vms/{exec_host_vm_id}", token)

            assert _signed_get(client, "/vms", token).json() == []
            vm_dirs = [
                p for p in workspaces_dir.iterdir() if not p.name.startswith("host_agent_state.db")
            ]
            assert vm_dirs == []
