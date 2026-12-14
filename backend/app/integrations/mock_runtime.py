"""Simulated VM runtime adapter for local development and CI tests.

IMPORTANT: MockRuntimeAdapter simulates VM lifecycle transitions in memory without
KVM or Firecracker hardware isolation. It must NEVER be represented as real microVM
execution.
"""

import asyncio
import logging
from typing import Literal
from uuid import UUID

from app.integrations.vm_runtime import (
    RuntimeCreateRequest,
    RuntimeCreateResult,
    RuntimeOperationError,
    RuntimeStatusResult,
    RuntimeStopRequest,
    RuntimeStopResult,
    StageCallback,
)

logger = logging.getLogger(__name__)


class MockRuntimeAdapter:
    """In-memory simulated Host Agent runtime for local Control Plane development."""

    runtime_name: str = "mock"
    is_simulated: bool = True

    def __init__(self, *, step_delay_seconds: float = 0.01) -> None:
        self.step_delay_seconds = step_delay_seconds
        self._active_vms: dict[str, dict[str, object]] = {}
        self._injected_failures: dict[UUID, Literal["provisioning", "starting", "stopping"]] = {}
        self._next_create_failure: Literal["provisioning", "starting"] | None = None

    @property
    def active_vm_ids(self) -> set[str]:
        """Return currently tracked simulated VM IDs (useful for leak checks in tests)."""
        return set(self._active_vms.keys())

    def inject_failure(
        self,
        vm_id: UUID,
        stage: Literal["provisioning", "starting", "stopping"],
    ) -> None:
        """Configure deterministic failure at a specific stage for testing failure/cleanup."""
        self._injected_failures[vm_id] = stage

    def inject_next_create_failure(self, stage: Literal["provisioning", "starting"]) -> None:
        """Fail the next create_vm call deterministically at the given stage."""
        self._next_create_failure = stage

    def clear_failure(self, vm_id: UUID) -> None:
        """Remove any injected failure rule for a VM."""
        self._injected_failures.pop(vm_id, None)

    async def create_vm(
        self,
        request: RuntimeCreateRequest,
        *,
        on_stage: StageCallback | None = None,
    ) -> RuntimeCreateResult:
        """Simulate provisioning, Firecracker boot, and guest readiness handshake."""
        host_vm_id = f"mock-{request.vm_id}"
        failure_stage = self._next_create_failure or self._injected_failures.get(request.vm_id)
        self._next_create_failure = None

        if on_stage is not None:
            await on_stage("provisioning", host_vm_id)
        if self.step_delay_seconds > 0:
            await asyncio.sleep(self.step_delay_seconds)

        if failure_stage == "provisioning":
            self._active_vms.pop(host_vm_id, None)
            raise RuntimeOperationError(
                code="MOCK_PROVISIONING_FAILED",
                message="Simulated provisioning failure",
                cleanup_completed=True,
            )

        self._active_vms[host_vm_id] = {
            "vm_id": str(request.vm_id),
            "profile": request.profile_name,
            "image": f"{request.image_name}:{request.image_version}",
            "state": "starting",
            "simulated": True,
        }

        if on_stage is not None:
            await on_stage("starting", host_vm_id)
        if self.step_delay_seconds > 0:
            await asyncio.sleep(self.step_delay_seconds)

        if failure_stage == "starting":
            # Ensure failed VM leaves zero leaked resources
            self._active_vms.pop(host_vm_id, None)
            raise RuntimeOperationError(
                code="MOCK_BOOT_FAILED",
                message="Simulated guest readiness timeout",
                cleanup_completed=True,
            )

        self._active_vms[host_vm_id]["state"] = "ready"
        logger.info(
            "mock_runtime_vm_ready",
            extra={
                "vm_id": str(request.vm_id),
                "host_vm_id": host_vm_id,
                "is_simulated": True,
            },
        )
        return RuntimeCreateResult(
            host_vm_id=host_vm_id,
            runtime_mode=self.runtime_name,
            is_simulated=True,
        )

    async def stop_vm(self, request: RuntimeStopRequest) -> RuntimeStopResult:
        """Simulate stopping and cleaning up a simulated VM workspace."""
        host_vm_id = request.host_vm_id or f"mock-{request.vm_id}"
        failure_stage = self._injected_failures.get(request.vm_id)

        if self.step_delay_seconds > 0:
            await asyncio.sleep(self.step_delay_seconds)

        if failure_stage == "stopping":
            raise RuntimeOperationError(
                code="MOCK_STOP_FAILED",
                message="Simulated stop/cleanup failure",
                cleanup_completed=False,
            )

        self._active_vms.pop(host_vm_id, None)
        logger.info(
            "mock_runtime_vm_stopped",
            extra={
                "vm_id": str(request.vm_id),
                "host_vm_id": host_vm_id,
                "is_simulated": True,
            },
        )
        return RuntimeStopResult(
            cleaned_up=True,
            runtime_mode=self.runtime_name,
            is_simulated=True,
        )

    async def get_vm_status(self, host_vm_id: str) -> RuntimeStatusResult | None:
        """Return simulated VM status if currently tracked."""
        record = self._active_vms.get(host_vm_id)
        if record is None:
            return None
        return RuntimeStatusResult(
            host_vm_id=host_vm_id,
            state=str(record["state"]),
            runtime_mode=self.runtime_name,
            is_simulated=True,
        )
