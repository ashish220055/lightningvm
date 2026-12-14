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

pytestmark = pytest.mark.kvm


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
            firecracker_bin=fc_bin,
            images_dir=images_dir,
            workspaces_dir=workspaces_dir,
            guest_ready_timeout_seconds=15.0,
            require_manifest_digest_match=True,
        )

        auth = {"Authorization": "Bearer kvm-test-token"}
        with TestClient(create_agent_app(settings)) as client:
            health = client.get("/health").json()
            assert health["status"] == "ready"
            assert health["kvm_available"] is True

            for _ in range(3):
                vm_id = str(uuid4())
                create_resp = client.post(
                    "/vms",
                    headers=auth,
                    json={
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
                )
                assert create_resp.status_code == 201, create_resp.text
                body = create_resp.json()
                assert body["is_simulated"] is False
                assert body["runtime_mode"] == "firecracker"
                host_vm_id = body["host_vm_id"]

                active = client.get("/vms", headers=auth).json()
                assert any(item["host_vm_id"] == host_vm_id for item in active)

                del_resp = client.delete(f"/vms/{host_vm_id}", headers=auth)
                assert del_resp.status_code == 200
                assert del_resp.json()["cleaned_up"] is True
                assert not (workspaces_dir / host_vm_id).exists()

            assert client.get("/vms", headers=auth).json() == []
            assert list(workspaces_dir.iterdir()) == []
