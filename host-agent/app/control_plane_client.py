"""Host Agent client for registering, heartbeating, and reconciling with the Control Plane."""

import asyncio
import logging
from uuid import UUID

import httpx

from app.config import HostAgentSettings
from app.firecracker import FirecrackerManager
from app.kvm import detect_host_capacity, probe_kvm_capabilities

logger = logging.getLogger(__name__)


class ControlPlaneReporter:
    """Handles Host Agent startup registration, reconciliation, and periodic heartbeats."""

    def __init__(
        self,
        settings: HostAgentSettings,
        manager: FirecrackerManager,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._manager = manager
        self._transport = transport
        self.host_id: UUID | None = None

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._settings.shared_token.get_secret_value()}",
            "Content-Type": "application/json",
        }

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._settings.control_plane_url.rstrip("/"),
            timeout=httpx.Timeout(10.0, connect=3.0),
            transport=self._transport,
        )

    async def register_and_reconcile(self, active_host_vm_ids: list[str]) -> UUID | None:
        """Register host metadata and send local VM inventory for reconciliation."""
        caps = probe_kvm_capabilities(self._settings.firecracker_bin)
        total_vcpu, total_memory_mb = detect_host_capacity()

        async with self._client() as client:
            reg_resp = await client.post(
                "/internal/hosts/register",
                headers=self._headers(),
                json={
                    "name": self._settings.host_name,
                    "agent_identity": self._settings.agent_identity,
                    "total_vcpu": total_vcpu,
                    "total_memory_mb": total_memory_mb,
                    "firecracker_version": caps.firecracker_version,
                },
            )
            reg_resp.raise_for_status()
            host_id = UUID(str(reg_resp.json()["host_id"]))
            self.host_id = host_id

            rec_resp = await client.post(
                f"/internal/hosts/{host_id}/reconcile",
                headers=self._headers(),
                json={"active_host_vm_ids": active_host_vm_ids},
            )
            rec_resp.raise_for_status()
            return host_id

    async def send_heartbeat_once(self) -> None:
        """Send a single capacity heartbeat to the Control Plane."""
        if self.host_id is None:
            return
        total_vcpu, total_memory_mb = detect_host_capacity()
        active_vms = await self._manager.list_active_vms()
        used_vcpu = sum(
            int(self._settings.allowed_profiles.get(str(vm["profile"]), {}).get("vcpu", 1))
            for vm in active_vms
        )
        used_mem = sum(
            int(self._settings.allowed_profiles.get(str(vm["profile"]), {}).get("memory_mb", 256))
            for vm in active_vms
        )
        async with self._client() as client:
            resp = await client.post(
                f"/internal/hosts/{self.host_id}/heartbeat",
                headers=self._headers(),
                json={
                    "available_vcpu": max(0, total_vcpu - used_vcpu),
                    "available_memory_mb": max(0, total_memory_mb - used_mem),
                    "running_vm_count": len(active_vms),
                },
            )
            resp.raise_for_status()

    async def run_heartbeat_loop(self, active_host_vm_ids: list[str]) -> None:
        """Continuously register (until accepted) and send periodic heartbeats."""
        while True:
            try:
                if self.host_id is None:
                    await self.register_and_reconcile(active_host_vm_ids)
                await self.send_heartbeat_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "control_plane_heartbeat_error",
                    extra={"error_type": type(exc).__name__},
                )
            await asyncio.sleep(self._settings.heartbeat_interval_seconds)
