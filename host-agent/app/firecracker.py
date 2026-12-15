"""Firecracker process management, trusted config generation, vsock readiness, and cleanup."""

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import HostAgentSettings
from app.metrics import (
    HOST_AGENT_EXECUTIONS_TOTAL,
    HOST_AGENT_RUNNING_VMS,
    HOST_AGENT_VM_BOOT_DURATION,
    HOST_AGENT_VM_STARTS_TOTAL,
)

logger = logging.getLogger(__name__)

_HOST_VM_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,120}$")


class AgentOperationError(Exception):
    """Structured error raised during Host Agent VM lifecycle operations."""

    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


@dataclass
class ManagedVm:
    """In-memory handle for a locally managed Firecracker microVM."""

    vm_id: str
    host_vm_id: str
    workspace_dir: Path
    vsock_path: Path
    guest_cid: int
    process: subprocess.Popen[bytes] | None
    pid: int
    profile_name: str
    image_ref: str


def _validate_safe_host_vm_id(host_vm_id: str) -> str:
    if not _HOST_VM_ID_RE.match(host_vm_id) or ".." in host_vm_id:
        raise AgentOperationError(
            code="INVALID_HOST_VM_ID",
            message="Invalid host_vm_id identifier",
            status_code=400,
        )
    return host_vm_id


def _truncate_utf8(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def _resolve_within(base_dir: Path, relative_path: str) -> Path:
    resolved_base = base_dir.resolve()
    candidate = (resolved_base / relative_path).resolve()
    if not candidate.is_relative_to(resolved_base):
        raise AgentOperationError(
            code="INVALID_IMAGE_PATH",
            message="Resolved artifact path escaped approved images directory",
            status_code=400,
        )
    return candidate


def _guest_cid_for_vm(vm_id: str) -> int:
    # Reserved CIDs: 0 (hypervisor), 1 (local), 2 (host). Use deterministic >= 3.
    return 3 + (zlib.crc32(vm_id.encode("utf-8")) % 0x7FFF_0000)


def _pid_is_firecracker(pid: int, host_vm_id: str) -> bool:
    if pid <= 0:
        return False
    cmdline_file = Path(f"/proc/{pid}/cmdline")
    if cmdline_file.is_file():
        try:
            cmdline = cmdline_file.read_bytes().replace(b"\x00", b" ").decode("utf-8", "ignore")
            return "firecracker" in cmdline and host_vm_id in cmdline
        except OSError:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class FirecrackerManager:
    """Manages Firecracker microVMs, restricted workspaces, vsock readiness, and cleanup."""

    def __init__(self, settings: HostAgentSettings) -> None:
        self._settings = settings
        self._vms: dict[str, ManagedVm] = {}
        self._lock = asyncio.Lock()

    def load_approved_image(
        self,
        *,
        image_name: str,
        image_version: str,
        kernel_digest: str,
        rootfs_digest: str,
    ) -> tuple[Path, Path]:
        """Resolve approved kernel and rootfs paths strictly from images_dir/manifest.json."""
        manifest_path = self._settings.images_dir / "manifest.json"
        if not manifest_path.is_file():
            raise AgentOperationError(
                code="IMAGE_MANIFEST_MISSING",
                message="Approved image manifest not found on host",
                status_code=500,
            )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for entry in manifest.get("images", []):
            if entry.get("name") == image_name and entry.get("version") == image_version:
                if self._settings.require_manifest_digest_match and (
                    entry.get("kernel_digest") != kernel_digest
                    or entry.get("rootfs_digest") != rootfs_digest
                ):
                    raise AgentOperationError(
                        code="IMAGE_DIGEST_MISMATCH",
                        message="Requested image digests do not match host manifest",
                        status_code=400,
                    )
                kernel_path = _resolve_within(self._settings.images_dir, str(entry["kernel_path"]))
                rootfs_path = _resolve_within(self._settings.images_dir, str(entry["rootfs_path"]))
                if not kernel_path.is_file() or not rootfs_path.is_file():
                    raise AgentOperationError(
                        code="IMAGE_ARTIFACT_MISSING",
                        message="Approved kernel or rootfs file is missing on host",
                        status_code=500,
                    )
                return kernel_path, rootfs_path

        raise AgentOperationError(
            code="IMAGE_NOT_ALLOWLISTED",
            message="Requested guest image is not allowlisted on this host",
            status_code=400,
        )

    def validate_profile(self, *, profile_name: str, vcpu: int, memory_mb: int) -> None:
        """Validate requested hardware profile against local Host Agent allowlists."""
        allowed = self._settings.allowed_profiles.get(profile_name)
        if allowed is None:
            raise AgentOperationError(
                code="PROFILE_NOT_ALLOWLISTED",
                message="Requested VM profile is not allowlisted on this host",
                status_code=400,
            )
        if int(allowed["vcpu"]) != vcpu or int(allowed["memory_mb"]) != memory_mb:
            raise AgentOperationError(
                code="PROFILE_SPEC_MISMATCH",
                message="Requested CPU or memory does not match host allowlisted profile",
                status_code=400,
            )

    @staticmethod
    def build_firecracker_config(
        *,
        kernel_path: Path,
        rootfs_copy_path: Path,
        vsock_path: Path,
        guest_cid: int,
        vcpu: int,
        memory_mb: int,
    ) -> dict[str, Any]:
        """Build Firecracker JSON configuration strictly from a trusted template."""
        return {
            "boot-source": {
                "kernel_image_path": str(kernel_path),
                "boot_args": "console=ttyS0 reboot=k panic=1 pci=off init=/sbin/init",
            },
            "drives": [
                {
                    "drive_id": "rootfs",
                    "path_on_host": str(rootfs_copy_path),
                    "is_root_device": True,
                    "is_read_only": False,
                }
            ],
            "machine-config": {
                "vcpu_count": vcpu,
                "mem_size_mib": memory_mb,
                "smt": False,
            },
            "vsock": {
                "guest_cid": guest_cid,
                "uds_path": str(vsock_path),
            },
        }

    async def _vsock_request(
        self,
        vsock_path: Path,
        payload: dict[str, Any],
        *,
        read_timeout: float = 5.0,
    ) -> dict[str, Any]:
        """Execute a Firecracker vsock CONNECT + single JSON-line request/response."""
        writer: asyncio.StreamWriter | None = None
        try:
            # Bound reader lines at 1 MiB so max_output_bytes (up to 256 KiB per
            # stream plus JSON envelope/escaping) fits cleanly without hitting the
            # default 64 KiB StreamReader limit.
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(str(vsock_path), limit=1024 * 1024),
                timeout=2.0,
            )
            writer.write(f"CONNECT {self._settings.guest_vsock_port}\n".encode("ascii"))
            await writer.drain()

            ok_line = await asyncio.wait_for(reader.readline(), timeout=2.0)
            if not ok_line.startswith(b"OK "):
                raise AgentOperationError(
                    code="GUEST_AGENT_UNAVAILABLE",
                    message="Guest vsock channel rejected connection",
                    status_code=503,
                )

            encoded = (json.dumps(payload) + "\n").encode("utf-8")
            if len(encoded) > 24576:
                raise AgentOperationError(
                    code="PAYLOAD_TOO_LARGE",
                    message="Execution payload exceeds vsock protocol limit",
                    status_code=413,
                )

            writer.write(encoded)
            await writer.drain()

            resp_line = await asyncio.wait_for(reader.readline(), timeout=read_timeout)
            if not resp_line:
                raise AgentOperationError(
                    code="GUEST_AGENT_UNAVAILABLE",
                    message="Guest agent closed connection unexpectedly",
                    status_code=503,
                )
            data = json.loads(resp_line.decode("utf-8"))
            if not isinstance(data, dict):
                raise AgentOperationError(
                    code="GUEST_AGENT_PROTOCOL_ERROR",
                    message="Invalid response from guest agent",
                    status_code=502,
                )
            return data
        except AgentOperationError:
            raise
        except Exception as exc:
            raise AgentOperationError(
                code="GUEST_AGENT_UNAVAILABLE",
                message=f"Guest agent unavailable ({type(exc).__name__})",
                status_code=503,
            ) from exc
        finally:
            if writer is not None:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass

    async def _probe_vsock_ready(self, vsock_path: Path) -> bool:
        """Execute a single Firecracker vsock CONNECT + ping handshake."""
        try:
            data = await self._vsock_request(vsock_path, {"type": "ping"}, read_timeout=1.0)
            return data.get("status") == "ready"
        except Exception:
            return False

    async def _wait_for_guest_ready(
        self,
        *,
        vsock_path: Path,
        process: subprocess.Popen[bytes],
    ) -> None:
        deadline = time.monotonic() + self._settings.guest_ready_timeout_seconds
        while time.monotonic() < deadline:
            exit_code = process.poll()
            if exit_code is not None:
                raise AgentOperationError(
                    code="FIRECRACKER_EXITED",
                    message=f"Firecracker exited unexpectedly (exit code {exit_code})",
                    status_code=500,
                )
            if await self._probe_vsock_ready(vsock_path):
                return
            await asyncio.sleep(0.05)

        raise AgentOperationError(
            code="GUEST_READINESS_TIMEOUT",
            message="Guest agent did not complete vsock readiness handshake before timeout",
            status_code=504,
        )

    @staticmethod
    def _spawn_firecracker(
        *,
        firecracker_bin: Path,
        api_sock_arg: str,
        config_path: Path,
        workspace_dir: Path,
        console_log_path: Path,
    ) -> subprocess.Popen[bytes]:
        with console_log_path.open("wb") as log_file:
            return subprocess.Popen(
                [
                    str(firecracker_bin),
                    "--api-sock",
                    api_sock_arg,
                    "--config-file",
                    str(config_path),
                ],
                stdout=log_file,
                stderr=subprocess.STDOUT,
                cwd=str(workspace_dir),
                start_new_session=True,
            )

    def _terminate_and_cleanup(
        self,
        *,
        host_vm_id: str,
        process: subprocess.Popen[bytes] | None,
        pid: int,
        workspace_dir: Path,
    ) -> None:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=self._settings.stop_grace_seconds)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2.0)
        elif _pid_is_firecracker(pid, host_vm_id):
            try:
                os.kill(pid, signal.SIGTERM)
                deadline = time.monotonic() + self._settings.stop_grace_seconds
                while time.monotonic() < deadline and _pid_is_firecracker(pid, host_vm_id):
                    time.sleep(0.05)
                if _pid_is_firecracker(pid, host_vm_id):
                    os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

        shutil.rmtree(workspace_dir, ignore_errors=True)

    async def create_vm(
        self,
        *,
        vm_id: str,
        profile_name: str,
        vcpu: int,
        memory_mb: int,
        image_name: str,
        image_version: str,
        kernel_digest: str,
        rootfs_digest: str,
    ) -> ManagedVm:
        """Create workspace, launch Firecracker, and verify guest readiness."""
        host_vm_id = _validate_safe_host_vm_id(f"fc-{vm_id}")

        async with self._lock:
            existing = self._vms.get(host_vm_id)
            if existing is not None:
                if existing.process is not None and existing.process.poll() is None:
                    return existing
                self._vms.pop(host_vm_id, None)

        self.validate_profile(profile_name=profile_name, vcpu=vcpu, memory_mb=memory_mb)
        kernel_path, rootfs_src_path = self.load_approved_image(
            image_name=image_name,
            image_version=image_version,
            kernel_digest=kernel_digest,
            rootfs_digest=rootfs_digest,
        )

        self._settings.workspaces_dir.mkdir(parents=True, exist_ok=True)
        workspace_dir = self._settings.workspaces_dir / host_vm_id
        shutil.rmtree(workspace_dir, ignore_errors=True)
        workspace_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
        os.chmod(workspace_dir, 0o700)

        rootfs_copy_path = workspace_dir / "rootfs.ext4"
        vsock_path = workspace_dir / "vsock.sock"
        config_path = workspace_dir / "vm_config.json"
        metadata_path = workspace_dir / "metadata.json"
        console_log_path = workspace_dir / "console.log"

        guest_cid = _guest_cid_for_vm(vm_id)
        boot_start = time.perf_counter()
        process: subprocess.Popen[bytes] | None = None

        try:
            await asyncio.to_thread(shutil.copyfile, rootfs_src_path, rootfs_copy_path)
            os.chmod(rootfs_copy_path, 0o600)

            fc_config = self.build_firecracker_config(
                kernel_path=kernel_path,
                rootfs_copy_path=rootfs_copy_path,
                vsock_path=Path("vsock.sock"),
                guest_cid=guest_cid,
                vcpu=vcpu,
                memory_mb=memory_mb,
            )
            config_path.write_text(json.dumps(fc_config, indent=2), encoding="utf-8")

            process = await asyncio.to_thread(
                self._spawn_firecracker,
                firecracker_bin=self._settings.firecracker_bin,
                api_sock_arg="firecracker.sock",
                config_path=config_path,
                workspace_dir=workspace_dir,
                console_log_path=console_log_path,
            )

            metadata_path.write_text(
                json.dumps(
                    {
                        "vm_id": vm_id,
                        "host_vm_id": host_vm_id,
                        "pid": process.pid,
                        "guest_cid": guest_cid,
                        "profile_name": profile_name,
                        "image_ref": f"{image_name}:{image_version}",
                    }
                ),
                encoding="utf-8",
            )

            await self._wait_for_guest_ready(vsock_path=vsock_path, process=process)
        except Exception:
            HOST_AGENT_VM_STARTS_TOTAL.labels(outcome="failed").inc()
            await asyncio.to_thread(
                self._terminate_and_cleanup,
                host_vm_id=host_vm_id,
                process=process,
                pid=process.pid if process else -1,
                workspace_dir=workspace_dir,
            )
            raise

        managed = ManagedVm(
            vm_id=vm_id,
            host_vm_id=host_vm_id,
            workspace_dir=workspace_dir,
            vsock_path=vsock_path,
            guest_cid=guest_cid,
            process=process,
            pid=process.pid,
            profile_name=profile_name,
            image_ref=f"{image_name}:{image_version}",
        )
        async with self._lock:
            self._vms[host_vm_id] = managed
            HOST_AGENT_RUNNING_VMS.set(len(self._vms))

        HOST_AGENT_VM_STARTS_TOTAL.labels(outcome="ready").inc()
        HOST_AGENT_VM_BOOT_DURATION.observe(time.perf_counter() - boot_start)
        logger.info("firecracker_vm_ready", extra={"host_vm_id": host_vm_id, "pid": process.pid})
        return managed

    async def stop_vm(self, host_vm_id: str) -> bool:
        """Idempotently stop a Firecracker microVM and delete its workspace."""
        safe_id = _validate_safe_host_vm_id(host_vm_id)
        async with self._lock:
            managed = self._vms.pop(safe_id, None)
            HOST_AGENT_RUNNING_VMS.set(len(self._vms))

        if managed is not None:
            await asyncio.to_thread(
                self._terminate_and_cleanup,
                host_vm_id=safe_id,
                process=managed.process,
                pid=managed.pid,
                workspace_dir=managed.workspace_dir,
            )
            return True

        workspace_dir = self._settings.workspaces_dir / safe_id
        if workspace_dir.exists():
            pid = -1
            meta_file = workspace_dir / "metadata.json"
            if meta_file.is_file():
                try:
                    pid = int(json.loads(meta_file.read_text(encoding="utf-8")).get("pid", -1))
                except Exception:
                    pid = -1
            await asyncio.to_thread(
                self._terminate_and_cleanup,
                host_vm_id=safe_id,
                process=None,
                pid=pid,
                workspace_dir=workspace_dir,
            )
        return True

    async def list_active_vms(self) -> list[dict[str, object]]:
        """Return currently alive VMs and prune crashed ones."""
        crashed: list[ManagedVm] = []
        active: list[dict[str, object]] = []
        async with self._lock:
            for host_vm_id, managed in list(self._vms.items()):
                alive = (
                    managed.process.poll() is None
                    if managed.process is not None
                    else _pid_is_firecracker(managed.pid, host_vm_id)
                )
                if not alive:
                    crashed.append(self._vms.pop(host_vm_id))
                else:
                    active.append(
                        {
                            "host_vm_id": managed.host_vm_id,
                            "vm_id": managed.vm_id,
                            "pid": managed.pid,
                            "profile": managed.profile_name,
                            "image": managed.image_ref,
                            "status": "ready",
                        }
                    )
            HOST_AGENT_RUNNING_VMS.set(len(self._vms))

        for item in crashed:
            logger.warning("pruning_crashed_firecracker_vm", extra={"host_vm_id": item.host_vm_id})
            await asyncio.to_thread(
                self._terminate_and_cleanup,
                host_vm_id=item.host_vm_id,
                process=item.process,
                pid=item.pid,
                workspace_dir=item.workspace_dir,
            )
        return active

    async def get_vm(self, host_vm_id: str) -> dict[str, object] | None:
        """Inspect a single active VM after checking process health."""
        safe_id = _validate_safe_host_vm_id(host_vm_id)
        for item in await self.list_active_vms():
            if item["host_vm_id"] == safe_id:
                return item
        return None

    async def _require_running_vm(self, host_vm_id: str) -> ManagedVm:
        safe_id = _validate_safe_host_vm_id(host_vm_id)
        async with self._lock:
            managed = self._vms.get(safe_id)
        if managed is None:
            raise AgentOperationError("VM_NOT_FOUND", "VM not found on host", status_code=404)
        alive = (
            managed.process.poll() is None
            if managed.process is not None
            else _pid_is_firecracker(managed.pid, safe_id)
        )
        if not alive:
            await self.list_active_vms()
            raise AgentOperationError(
                "VM_NOT_READY",
                "VM is no longer running on host",
                status_code=409,
            )
        return managed

    async def execute_command(
        self,
        host_vm_id: str,
        *,
        execution_id: str,
        command: str,
        timeout_seconds: int,
        max_output_bytes: int,
    ) -> dict[str, object]:
        """Run a bounded command inside the microVM via the vsock guest agent."""
        managed = await self._require_running_vm(host_vm_id)
        if len(command.encode("utf-8")) > 16384:
            raise AgentOperationError(
                code="PAYLOAD_TOO_LARGE",
                message="Command exceeds maximum permitted byte size",
                status_code=413,
            )

        data = await self._vsock_request(
            managed.vsock_path,
            {
                "type": "exec",
                "execution_id": execution_id,
                "command": command,
                "timeout_seconds": timeout_seconds,
                "max_output_bytes": max_output_bytes,
            },
            read_timeout=float(timeout_seconds) + 5.0,
        )
        if data.get("status") == "error":
            raise AgentOperationError(
                code=str(data.get("code", "GUEST_EXECUTION_ERROR")),
                message=str(data.get("message", "Guest agent rejected execution")),
                status_code=400,
            )

        stdout = _truncate_utf8(str(data.get("stdout", "")), max_output_bytes)
        stderr = _truncate_utf8(str(data.get("stderr", "")), max_output_bytes)
        truncated = bool(data.get("truncated", False)) or (
            stdout != data.get("stdout", "") or stderr != data.get("stderr", "")
        )
        exec_status = str(data.get("status", "failed"))
        HOST_AGENT_EXECUTIONS_TOTAL.labels(outcome=exec_status).inc()
        return {
            "status": exec_status,
            "exit_code": data.get("exit_code"),
            "stdout": stdout,
            "stderr": stderr,
            "duration_ms": int(data.get("duration_ms", 0)),
            "truncated": truncated,
        }

    async def cancel_execution(
        self,
        host_vm_id: str,
        *,
        execution_id: str,
    ) -> dict[str, object]:
        """Send an execution cancellation request to the guest agent over vsock."""
        managed = await self._require_running_vm(host_vm_id)
        data = await self._vsock_request(
            managed.vsock_path,
            {"type": "cancel", "execution_id": execution_id},
            read_timeout=5.0,
        )
        return {
            "status": str(data.get("status", "not_found")),
            "found": bool(data.get("found", False)),
        }

    async def reconcile_on_startup(self) -> list[str]:
        """Scan workspaces after agent restart, adopt live Firecracker VMs, clean orphans."""
        self._settings.workspaces_dir.mkdir(parents=True, exist_ok=True)
        active_ids: list[str] = []

        for entry in self._settings.workspaces_dir.iterdir():
            if not entry.is_dir():
                continue
            host_vm_id = entry.name
            meta_file = entry / "metadata.json"
            if not meta_file.is_file():
                shutil.rmtree(entry, ignore_errors=True)
                continue
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                pid = int(meta.get("pid", -1))
                vm_id = str(meta.get("vm_id", ""))
                guest_cid = int(meta.get("guest_cid", 3))
                profile_name = str(meta.get("profile_name", "unknown"))
                image_ref = str(meta.get("image_ref", "unknown"))
            except Exception:
                shutil.rmtree(entry, ignore_errors=True)
                continue

            if _pid_is_firecracker(pid, host_vm_id):
                async with self._lock:
                    self._vms[host_vm_id] = ManagedVm(
                        vm_id=vm_id,
                        host_vm_id=host_vm_id,
                        workspace_dir=entry,
                        vsock_path=entry / "vsock.sock",
                        guest_cid=guest_cid,
                        process=None,
                        pid=pid,
                        profile_name=profile_name,
                        image_ref=image_ref,
                    )
                active_ids.append(host_vm_id)
            else:
                logger.info("cleaning_orphaned_workspace", extra={"host_vm_id": host_vm_id})
                shutil.rmtree(entry, ignore_errors=True)

        async with self._lock:
            HOST_AGENT_RUNNING_VMS.set(len(self._vms))
        return active_ids
