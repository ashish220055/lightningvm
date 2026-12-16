#!/usr/bin/env python3
"""Real Firecracker + /dev/kvm latency benchmark (cold boot, guest exec, snapshot/restore).

Run on Linux / WSL2 with KVM access inside host-agent's virtualenv:
    wsl -d Ubuntu-24.04 -- bash -lc "cd /mnt/c/Users/ashis/Desktop/lightningvm/host-agent && \
      .venv/bin/python ../benchmarks/scripts/benchmark_kvm_firecracker.py --samples 100"
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "host-agent"))

from app.config import HostAgentSettings  # noqa: E402

HostAgentSettings.model_config["env_file"] = ".env"
from app.kvm import probe_kvm_capabilities  # noqa: E402
from app.main import create_agent_app  # noqa: E402
from app.security import compute_request_signature  # noqa: E402


def _signed_headers(
    *,
    method: str,
    path: str,
    body: bytes,
    bearer_token: str,
    hmac_secret: str,
    request_id: str,
) -> dict[str, str]:
    ts = str(int(time.time()))
    nonce = uuid4().hex
    sig = compute_request_signature(
        hmac_secret=hmac_secret,
        method=method,
        path=path,
        timestamp=ts,
        nonce=nonce,
        body=body,
    )
    return {
        "Authorization": f"Bearer {bearer_token}",
        "X-Request-ID": request_id,
        "X-Request-Timestamp": ts,
        "X-Request-Nonce": nonce,
        "X-Request-Signature": sig,
        "Content-Type": "application/json",
    }


def _unix_http_request(
    socket_path: Path, method: str, path: str, payload: dict[str, object]
) -> tuple[int, str]:
    with httpx.Client(transport=httpx.HTTPTransport(uds=str(socket_path)), timeout=5.0) as client:
        resp = client.request(method, f"http://localhost{path}", json=payload)
        return resp.status_code, resp.text


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return sorted_values[lo]
    frac = rank - lo
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac


def _summarize(values: list[float], failures: int = 0) -> dict[str, object]:
    ordered = sorted(values)
    total = len(ordered) + failures
    avg_val = round(sum(ordered) / len(ordered), 2) if ordered else None
    fail_rate = round((failures / total) * 100.0, 2) if total > 0 else 0.0
    return {
        "sample_count": total,
        "success_count": len(ordered),
        "failure_count": failures,
        "failure_rate_pct": fail_rate,
        "concurrency": 1,
        "min_ms": round(ordered[0], 2) if ordered else None,
        "avg_ms": avg_val,
        "p50_ms": round(_percentile(ordered, 50), 2) if ordered else None,
        "p95_ms": round(_percentile(ordered, 95), 2) if ordered else None,
        "p99_ms": round(_percentile(ordered, 99), 2) if ordered else None,
        "max_ms": round(ordered[-1], 2) if ordered else None,
    }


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


def _run_snapshot_experiment(
    *,
    fc_bin: Path,
    kernel_path: Path,
    rootfs_path: Path,
    samples: int,
) -> dict[str, object]:
    """Measure raw Firecracker snapshot creation + LoadSnapshot restore latency on /dev/kvm."""
    restore_ms: list[float] = []
    create_ms: list[float] = []
    failures = 0

    with tempfile.TemporaryDirectory(prefix="lvm-snap-") as raw_dir:
        base = Path(raw_dir)
        mem_file = base / "vm.mem"
        snap_file = base / "vm.snap"
        drive_copy = base / "rootfs.ext4"
        shutil.copy2(rootfs_path, drive_copy)

        sock1 = base / "fc-src.sock"
        vsock1 = base / "fc-src.vsock"
        log1 = base / "fc-src.log"
        proc1 = subprocess.Popen(
            [str(fc_bin), "--api-sock", str(sock1)],
            stdout=open(log1, "wb"),
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 5.0
            while not sock1.exists() and time.monotonic() < deadline:
                time.sleep(0.01)

            _unix_http_request(
                sock1,
                "PUT",
                "/machine-config",
                {"vcpu_count": 1, "mem_size_mib": 256, "smt": False},
            )
            _unix_http_request(
                sock1,
                "PUT",
                "/boot-source",
                {
                    "kernel_image_path": str(kernel_path),
                    "boot_args": (
                        "console=ttyS0 reboot=k panic=1 pci=off "
                        "quiet 8250.nr_uarts=0 init=/sbin/init"
                    ),
                },
            )
            _unix_http_request(
                sock1,
                "PUT",
                "/drives/rootfs",
                {
                    "drive_id": "rootfs",
                    "path_on_host": str(drive_copy),
                    "is_root_device": True,
                    "is_read_only": False,
                },
            )
            _unix_http_request(
                sock1,
                "PUT",
                "/vsock",
                {"guest_cid": 300, "uds_path": str(vsock1)},
            )
            _unix_http_request(sock1, "PUT", "/actions", {"action_type": "InstanceStart"})

            # Wait briefly for guest boot before snapshotting
            time.sleep(1.5)

            _unix_http_request(sock1, "PATCH", "/vm", {"state": "Paused"})
            t0 = time.perf_counter()
            _unix_http_request(
                sock1,
                "PUT",
                "/snapshot/create",
                {
                    "snapshot_type": "Full",
                    "snapshot_path": str(snap_file),
                    "mem_file_path": str(mem_file),
                },
            )
            create_ms.append((time.perf_counter() - t0) * 1000.0)
        finally:
            proc1.terminate()
            proc1.wait(timeout=5)
            vsock1.unlink(missing_ok=True)
            sock1.unlink(missing_ok=True)

        for idx in range(samples):
            sock2 = base / f"fc-dst-{idx}.sock"
            log2 = base / f"fc-dst-{idx}.log"
            t_start = time.perf_counter()
            proc2 = subprocess.Popen(
                [str(fc_bin), "--api-sock", str(sock2)],
                stdout=open(log2, "wb"),
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                dl = time.monotonic() + 5.0
                while not sock2.exists() and time.monotonic() < dl:
                    time.sleep(0.002)
                code, resp = _unix_http_request(
                    sock2,
                    "PUT",
                    "/snapshot/load",
                    {
                        "snapshot_path": str(snap_file),
                        "mem_backend": {"backend_path": str(mem_file), "backend_type": "File"},
                        "enable_diff_snapshots": False,
                        "resume_vm": True,
                    },
                )
                if code >= 300:
                    raise RuntimeError(f"snapshot load failed ({code}): {resp}")
                restore_ms.append((time.perf_counter() - t_start) * 1000.0)
            except Exception:
                failures += 1
            finally:
                proc2.terminate()
                try:
                    proc2.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc2.kill()
                    proc2.wait(timeout=2)
                sock2.unlink(missing_ok=True)
                vsock1.unlink(missing_ok=True)

    return {
        "snapshot_create_ms": _summarize(create_ms),
        "snapshot_restore_ms": _summarize(restore_ms, failures=failures),
    }


def main() -> int:
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser(description="Benchmark real Firecracker KVM microVMs")
    parser.add_argument("--samples", type=int, default=100, help="Cold boot sample count")
    parser.add_argument(
        "--snapshot-samples",
        type=int,
        default=100,
        help="Snapshot restore sample count",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional JSON output file path",
    )
    args = parser.parse_args()

    fc_bin, images_dir = _resolve_kvm_paths()
    caps = probe_kvm_capabilities(fc_bin)
    if not caps.is_ready:
        raise SystemExit(
            f"KVM prerequisites unavailable: kvm_rw={caps.kvm_rw}, "
            f"vsock_rw={caps.vsock_rw}, fc={caps.firecracker_exists}"
        )

    manifest = json.loads((images_dir / "manifest.json").read_text(encoding="utf-8"))
    image_entry = manifest["images"][0]
    kernel_path = images_dir / image_entry["kernel_path"]
    rootfs_path = images_dir / image_entry["rootfs_path"]

    cold_boot_ms: list[float] = []
    exec_ms: list[float] = []
    stop_ms: list[float] = []
    failures = 0

    with tempfile.TemporaryDirectory(prefix="lvm-bench-") as raw_dir:
        hmac_secret = "bench-hmac-secret-32-chars-minimum"
        settings = HostAgentSettings(
            _env_file=None,
            enable_control_plane_sync=False,
            shared_token="bench-host-token",
            hmac_secret=hmac_secret,
            require_replay_protection=False,
            firecracker_bin=fc_bin,
            images_dir=images_dir,
            workspaces_dir=Path(raw_dir) / "ws",
            guest_ready_timeout_seconds=15.0,
            require_manifest_digest_match=True,
        )
        with TestClient(create_agent_app(settings)) as client:
            for _ in range(args.samples):
                vm_id = str(uuid4())
                host_vm_id: str | None = None
                try:
                    t0 = time.perf_counter()
                    create_body = json.dumps(
                        {
                            "vm_id": vm_id,
                            "request_id": f"bench-{vm_id}",
                            "profile_name": "small",
                            "vcpu": 1,
                            "memory_mb": 256,
                            "disk_mb": 512,
                            "image_name": image_entry["name"],
                            "image_version": image_entry["version"],
                            "kernel_digest": image_entry["kernel_digest"],
                            "rootfs_digest": image_entry["rootfs_digest"],
                        }
                    ).encode("utf-8")
                    create_res = client.post(
                        "/vms",
                        content=create_body,
                        headers=_signed_headers(
                            method="POST",
                            path="/vms",
                            body=create_body,
                            bearer_token="bench-host-token",
                            hmac_secret=hmac_secret,
                            request_id=f"bench-create-{vm_id}",
                        ),
                    )
                    if create_res.status_code >= 300:
                        raise RuntimeError(f"create failed: {create_res.text}")
                    cold_boot_ms.append((time.perf_counter() - t0) * 1000.0)
                    host_vm_id = create_res.json()["host_vm_id"]

                    t_ex = time.perf_counter()
                    ex_id = str(uuid4())
                    exec_path = f"/vms/{host_vm_id}/executions"
                    exec_body = json.dumps(
                        {
                            "execution_id": ex_id,
                            "command": "python3 -c \"print('bench')\"",
                            "timeout_seconds": 10,
                            "max_output_bytes": 65536,
                        }
                    ).encode("utf-8")
                    ex_res = client.post(
                        exec_path,
                        content=exec_body,
                        headers=_signed_headers(
                            method="POST",
                            path=exec_path,
                            body=exec_body,
                            bearer_token="bench-host-token",
                            hmac_secret=hmac_secret,
                            request_id=f"bench-exec-{ex_id}",
                        ),
                    )
                    if ex_res.status_code >= 300 or ex_res.json().get("exit_code") != 0:
                        raise RuntimeError(f"exec failed: {ex_res.text}")
                    exec_ms.append((time.perf_counter() - t_ex) * 1000.0)
                except Exception:
                    failures += 1
                finally:
                    if host_vm_id:
                        t_stop = time.perf_counter()
                        del_path = f"/vms/{host_vm_id}"
                        client.delete(
                            del_path,
                            headers=_signed_headers(
                                method="DELETE",
                                path=del_path,
                                body=b"",
                                bearer_token="bench-host-token",
                                hmac_secret=hmac_secret,
                                request_id=f"bench-del-{vm_id}",
                            ),
                        )
                        stop_ms.append((time.perf_counter() - t_stop) * 1000.0)

    snap_results = _run_snapshot_experiment(
        fc_bin=fc_bin,
        kernel_path=kernel_path,
        rootfs_path=rootfs_path,
        samples=args.snapshot_samples,
    )

    fc_ver = subprocess.check_output([str(fc_bin), "--version"], text=True).strip().splitlines()[0]
    report = {
        "environment": {
            "platform": platform.platform(),
            "kernel": platform.release(),
            "cpu_count": os.cpu_count(),
            "hostname": socket.gethostname(),
            "firecracker_version": fc_ver,
            "image": f"{image_entry['name']}:{image_entry['version']}",
            "profile": "small (1 vCPU, 256 MiB RAM)",
        },
        "cold_boot_to_vsock_ready_ms": _summarize(cold_boot_ms, failures=failures),
        "vsock_exec_python_hello_ms": _summarize(exec_ms),
        "vm_stop_cleanup_ms": _summarize(stop_ms),
        "snapshot_experiment": snap_results,
    }

    output_text = json.dumps(report, indent=2)
    print(output_text)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(output_text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
