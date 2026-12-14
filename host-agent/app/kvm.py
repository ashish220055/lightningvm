"""KVM, vhost-vsock, Firecracker binary, and host capacity probes."""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class KvmCapabilities:
    """Observed host virtualization and Firecracker capabilities."""

    kvm_exists: bool
    kvm_rw: bool
    vsock_exists: bool
    vsock_rw: bool
    firecracker_exists: bool
    firecracker_version: str | None

    @property
    def is_ready(self) -> bool:
        """Return True when the host can launch Firecracker microVMs with vsock."""
        return self.kvm_rw and self.vsock_rw and self.firecracker_exists


def probe_kvm_capabilities(firecracker_bin: Path) -> KvmCapabilities:
    """Check /dev/kvm, /dev/vhost-vsock, and the pinned Firecracker binary."""
    kvm_path = Path("/dev/kvm")
    vsock_path = Path("/dev/vhost-vsock")

    kvm_exists = kvm_path.exists()
    kvm_rw = kvm_exists and os.access(kvm_path, os.R_OK | os.W_OK)

    vsock_exists = vsock_path.exists()
    vsock_rw = vsock_exists and os.access(vsock_path, os.R_OK | os.W_OK)

    fc_exists = firecracker_bin.is_file() and os.access(firecracker_bin, os.X_OK)
    fc_version: str | None = None
    if fc_exists:
        try:
            proc = subprocess.run(
                [str(firecracker_bin), "--version"],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                fc_version = proc.stdout.strip().splitlines()[0]
        except Exception:
            fc_version = None

    return KvmCapabilities(
        kvm_exists=kvm_exists,
        kvm_rw=kvm_rw,
        vsock_exists=vsock_exists,
        vsock_rw=vsock_rw,
        firecracker_exists=fc_exists,
        firecracker_version=fc_version,
    )


def detect_host_capacity() -> tuple[int, int]:
    """Return (total_vcpu, total_memory_mb) for the current Linux host."""
    total_vcpu = os.cpu_count() or 1
    total_memory_mb = 1024
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    total_memory_mb = max(256, int(parts[1]) // 1024)
                break
    return total_vcpu, total_memory_mb
