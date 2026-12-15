"""Host Agent client for mTLS/authenticated registration, reconciliation, and heartbeats."""

import asyncio
import json
import logging
import os
from pathlib import Path
from uuid import UUID, uuid4

import httpx

from app.config import HostAgentSettings
from app.firecracker import FirecrackerManager
from app.kvm import detect_host_capacity, probe_kvm_capabilities
from app.security import build_client_ssl_context

logger = logging.getLogger(__name__)


class ControlPlaneReporter:
    """Handles Host Agent startup registration, credential adoption, reconciliation, heartbeats."""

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
        self._cred_path: Path = settings.credential_state_file or (
            settings.workspaces_dir / ".agent_credential.json"
        )
        self._active_token: str = self._load_initial_token()

    def _load_initial_token(self) -> str:
        if self._cred_path.is_file():
            try:
                data = json.loads(self._cred_path.read_text(encoding="utf-8"))
                saved = str(data.get("agent_token") or "").strip()
                if saved:
                    return saved
            except Exception:
                pass
        if self._settings.control_plane_token is not None:
            return self._settings.control_plane_token.get_secret_value()
        return self._settings.shared_token.get_secret_value()

    def _persist_agent_token(self, host_id: UUID, token: str) -> None:
        self._active_token = token
        self._cred_path.parent.mkdir(parents=True, exist_ok=True)
        self._cred_path.write_text(
            json.dumps({"host_id": str(host_id), "agent_token": token}),
            encoding="utf-8",
        )
        os.chmod(self._cred_path, 0o600)

    def _headers(self, request_id: str | None = None) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._active_token}",
            "Content-Type": "application/json",
            "X-Request-ID": request_id or str(uuid4()),
        }

    def _client(self) -> httpx.AsyncClient:
        verify = build_client_ssl_context(
            ca_file=self._settings.tls_ca_file,
            cert_file=self._settings.tls_cert_file,
            key_file=self._settings.tls_key_file,
        )
        return httpx.AsyncClient(
            base_url=self._settings.control_plane_url.rstrip("/"),
            timeout=httpx.Timeout(10.0, connect=3.0),
            verify=verify,
            transport=self._transport,
        )

    async def register_and_reconcile(self, active_host_vm_ids: list[str]) -> UUID | None:
        """Register host metadata, adopt issued agent token if bootstrapped, and reconcile."""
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
            reg_body = reg_resp.json()
            host_id = UUID(str(reg_body["host_id"]))
            self.host_id = host_id

            exchanged_token = reg_body.get("agent_token")
            if isinstance(exchanged_token, str) and exchanged_token:
                self._persist_agent_token(host_id, exchanged_token)

            rec_resp = await client.post(
                f"/internal/hosts/{host_id}/reconcile",
                headers=self._headers(),
                json={"active_host_vm_ids": active_host_vm_ids},
            )
            rec_resp.raise_for_status()
            return host_id

    async def send_heartbeat_once(self) -> None:
        """Send a single capacity heartbeat with request correlation to the Control Plane."""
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
