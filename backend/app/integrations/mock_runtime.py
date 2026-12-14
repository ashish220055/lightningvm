"""Simulated VM runtime adapter for local development and CI tests.

IMPORTANT: MockRuntimeAdapter simulates VM lifecycle transitions and bounded command
results in memory without KVM/Firecracker isolation or host shell execution. It must
NEVER be represented as real microVM execution.
"""

import asyncio
import logging
import re
import time
from typing import Literal
from uuid import UUID

from app.integrations.vm_runtime import (
    RuntimeCancelRequest,
    RuntimeCancelResult,
    RuntimeCreateRequest,
    RuntimeCreateResult,
    RuntimeExecuteRequest,
    RuntimeExecuteResult,
    RuntimeOperationError,
    RuntimeStatusResult,
    RuntimeStopRequest,
    RuntimeStopResult,
    StageCallback,
)

logger = logging.getLogger(__name__)

_SLEEP_RE = re.compile(r"sleep\s+(\d+(?:\.\d+)?)", re.IGNORECASE)


def _truncate_utf8(text: str, max_bytes: int) -> tuple[str, bool]:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text, False
    return raw[:max_bytes].decode("utf-8", errors="ignore"), True


class MockRuntimeAdapter:
    """In-memory simulated Host Agent runtime for local Control Plane development."""

    runtime_name: str = "mock"
    is_simulated: bool = True

    def __init__(self, *, step_delay_seconds: float = 0.01) -> None:
        self.step_delay_seconds = step_delay_seconds
        self._active_vms: dict[str, dict[str, object]] = {}
        self._injected_failures: dict[UUID, Literal["provisioning", "starting", "stopping"]] = {}
        self._next_create_failure: Literal["provisioning", "starting"] | None = None
        self._unavailable_guest_vms: set[UUID] = set()
        self._cancel_events: dict[UUID, asyncio.Event] = {}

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

    def set_guest_agent_unavailable(self, vm_id: UUID, unavailable: bool = True) -> None:
        """Simulate guest agent unreachability for execution failure tests."""
        if unavailable:
            self._unavailable_guest_vms.add(vm_id)
        else:
            self._unavailable_guest_vms.discard(vm_id)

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
        self._unavailable_guest_vms.discard(request.vm_id)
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

    async def execute_command(self, request: RuntimeExecuteRequest) -> RuntimeExecuteResult:
        """Simulate bounded guest command execution in memory (no host shell execution)."""
        host_vm_id = request.host_vm_id or f"mock-{request.vm_id}"
        if request.vm_id in self._unavailable_guest_vms or host_vm_id not in self._active_vms:
            raise RuntimeOperationError(
                code="GUEST_AGENT_UNAVAILABLE",
                message="Simulated guest agent is unavailable",
                cleanup_completed=True,
            )

        started = time.perf_counter()
        cancel_event = asyncio.Event()
        self._cancel_events[request.execution_id] = cancel_event

        try:
            cmd = request.command.strip()
            sleep_match = _SLEEP_RE.search(cmd)
            if sleep_match:
                requested_sleep = float(sleep_match.group(1))
                wait_for = min(requested_sleep, float(request.timeout_seconds))
                try:
                    await asyncio.wait_for(cancel_event.wait(), timeout=wait_for)
                    return RuntimeExecuteResult(
                        status="cancelled",
                        exit_code=None,
                        stdout="",
                        stderr="",
                        duration_ms=max(0, int((time.perf_counter() - started) * 1000)),
                        truncated=False,
                        runtime_mode=self.runtime_name,
                        is_simulated=True,
                    )
                except TimeoutError:
                    if requested_sleep > request.timeout_seconds:
                        return RuntimeExecuteResult(
                            status="timed_out",
                            exit_code=None,
                            stdout="",
                            stderr="",
                            duration_ms=max(0, int((time.perf_counter() - started) * 1000)),
                            truncated=False,
                            runtime_mode=self.runtime_name,
                            is_simulated=True,
                        )

            if self.step_delay_seconds > 0:
                await asyncio.sleep(self.step_delay_seconds)

            if cancel_event.is_set() or host_vm_id not in self._active_vms:
                status = "cancelled" if cancel_event.is_set() else "failed"
                return RuntimeExecuteResult(
                    status=status,
                    exit_code=None if status == "cancelled" else 1,
                    stdout="",
                    stderr="" if status == "cancelled" else "VM stopped during execution",
                    duration_ms=max(0, int((time.perf_counter() - started) * 1000)),
                    truncated=False,
                    runtime_mode=self.runtime_name,
                    is_simulated=True,
                )

            stdout = ""
            stderr = ""
            exit_code = 0

            if "print(1 + 1)" in cmd:
                stdout = "2\n"
            elif "exit " in cmd:
                exit_match = re.search(r"exit\s+(\d+)", cmd)
                exit_code = int(exit_match.group(1)) if exit_match else 1
                stderr = f"[simulated] exited with {exit_code}\n"
            elif "BIG_OUTPUT" in cmd:
                stdout = "X" * (request.max_output_bytes + 4096)
            elif cmd.startswith("echo "):
                stdout = cmd[5:].strip().strip("'\"") + "\n"
            else:
                stdout = f"[simulated] executed: {cmd}\n"

            stdout, t_out = _truncate_utf8(stdout, request.max_output_bytes)
            stderr, t_err = _truncate_utf8(stderr, request.max_output_bytes)
            duration_ms = max(0, int((time.perf_counter() - started) * 1000))

            return RuntimeExecuteResult(
                status="succeeded" if exit_code == 0 else "failed",
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                duration_ms=duration_ms,
                truncated=t_out or t_err,
                runtime_mode=self.runtime_name,
                is_simulated=True,
            )
        finally:
            self._cancel_events.pop(request.execution_id, None)

    async def cancel_execution(self, request: RuntimeCancelRequest) -> RuntimeCancelResult:
        """Signal cancellation for an in-flight simulated execution."""
        ev = self._cancel_events.get(request.execution_id)
        if ev is not None:
            ev.set()
            return RuntimeCancelResult(cancelled=True)
        return RuntimeCancelResult(cancelled=False)
