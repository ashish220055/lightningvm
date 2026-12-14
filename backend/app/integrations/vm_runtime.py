"""Abstract VM runtime adapter contract decoupling Control Plane from Firecracker."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class RuntimeCreateRequest:
    """Parameters passed to a VM runtime adapter to provision a microVM."""

    vm_id: UUID
    profile_name: str
    vcpu: int
    memory_mb: int
    disk_mb: int
    image_name: str
    image_version: str
    kernel_digest: str
    rootfs_digest: str
    request_id: str


@dataclass(frozen=True, slots=True)
class RuntimeCreateResult:
    """Result of provisioning and guest readiness handshake."""

    host_vm_id: str
    runtime_mode: str
    is_simulated: bool


@dataclass(frozen=True, slots=True)
class RuntimeStopRequest:
    """Parameters passed to a VM runtime adapter to stop and clean up a microVM."""

    vm_id: UUID
    host_vm_id: str | None
    request_id: str


@dataclass(frozen=True, slots=True)
class RuntimeStopResult:
    """Result of stopping and cleaning up VM resources."""

    cleaned_up: bool
    runtime_mode: str
    is_simulated: bool


@dataclass(frozen=True, slots=True)
class RuntimeStatusResult:
    """Observed runtime state of a VM."""

    host_vm_id: str
    state: str
    runtime_mode: str
    is_simulated: bool


@dataclass(frozen=True, slots=True)
class RuntimeExecuteRequest:
    """Bounded command execution parameters sent to a runtime adapter."""

    vm_id: UUID
    host_vm_id: str | None
    execution_id: UUID
    command: str
    timeout_seconds: int
    max_output_bytes: int
    request_id: str


@dataclass(frozen=True, slots=True)
class RuntimeExecuteResult:
    """Bounded execution result returned by a runtime adapter."""

    status: str
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    truncated: bool
    runtime_mode: str
    is_simulated: bool


@dataclass(frozen=True, slots=True)
class RuntimeCancelRequest:
    """Execution cancellation parameters sent to a runtime adapter."""

    vm_id: UUID
    host_vm_id: str | None
    execution_id: UUID
    request_id: str


@dataclass(frozen=True, slots=True)
class RuntimeCancelResult:
    """Execution cancellation acknowledgement."""

    cancelled: bool


class RuntimeOperationError(Exception):
    """Structured failure raised by a VM runtime adapter."""

    def __init__(self, code: str, message: str, *, cleanup_completed: bool = True) -> None:
        self.code = code
        self.message = message
        self.cleanup_completed = cleanup_completed
        super().__init__(message)


StageCallback = Callable[[str, str | None], Awaitable[None]]


class VMRuntimeAdapter(Protocol):
    """Lifecycle and execution interface implemented by Mock and Firecracker runtimes."""

    runtime_name: str
    is_simulated: bool

    async def create_vm(
        self,
        request: RuntimeCreateRequest,
        *,
        on_stage: StageCallback | None = None,
    ) -> RuntimeCreateResult:
        """Provision a VM and wait for readiness."""

    async def stop_vm(self, request: RuntimeStopRequest) -> RuntimeStopResult:
        """Stop a VM and clean up all local resources."""

    async def get_vm_status(self, host_vm_id: str) -> RuntimeStatusResult | None:
        """Inspect a VM's runtime status if present."""

    async def execute_command(self, request: RuntimeExecuteRequest) -> RuntimeExecuteResult:
        """Execute a bounded command inside a running VM."""

    async def cancel_execution(self, request: RuntimeCancelRequest) -> RuntimeCancelResult:
        """Cancel an active command execution inside a running VM."""
