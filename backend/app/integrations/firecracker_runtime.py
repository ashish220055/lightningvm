"""Real Firecracker VM runtime adapter delegating to the Linux/KVM Host Agent."""

from app.integrations.host_agent_client import HostAgentClient
from app.integrations.vm_runtime import (
    RuntimeCancelRequest,
    RuntimeCancelResult,
    RuntimeCreateRequest,
    RuntimeCreateResult,
    RuntimeExecuteRequest,
    RuntimeExecuteResult,
    RuntimeStatusResult,
    RuntimeStopRequest,
    RuntimeStopResult,
    StageCallback,
)


class FirecrackerRuntimeAdapter:
    """VMRuntimeAdapter backed by a real Host Agent driving Firecracker over KVM."""

    runtime_name: str = "firecracker"
    is_simulated: bool = False

    def __init__(self, client: HostAgentClient) -> None:
        self._client = client

    async def create_vm(
        self,
        request: RuntimeCreateRequest,
        *,
        on_stage: StageCallback | None = None,
    ) -> RuntimeCreateResult:
        """Ask the Host Agent to boot a Firecracker microVM and complete vsock readiness."""
        host_vm_id = f"fc-{request.vm_id}"
        if on_stage is not None:
            await on_stage("provisioning", host_vm_id)
            await on_stage("starting", host_vm_id)

        result = await self._client.create_vm(
            {
                "vm_id": str(request.vm_id),
                "request_id": request.request_id,
                "profile_name": request.profile_name,
                "vcpu": request.vcpu,
                "memory_mb": request.memory_mb,
                "disk_mb": request.disk_mb,
                "image_name": request.image_name,
                "image_version": request.image_version,
                "kernel_digest": request.kernel_digest,
                "rootfs_digest": request.rootfs_digest,
            },
            request_id=request.request_id,
        )
        return RuntimeCreateResult(
            host_vm_id=str(result.get("host_vm_id", host_vm_id)),
            runtime_mode=self.runtime_name,
            is_simulated=False,
        )

    async def stop_vm(self, request: RuntimeStopRequest) -> RuntimeStopResult:
        """Ask the Host Agent to stop the Firecracker microVM and clean up its workspace."""
        host_vm_id = request.host_vm_id or f"fc-{request.vm_id}"
        result = await self._client.stop_vm(host_vm_id, request_id=request.request_id)
        return RuntimeStopResult(
            cleaned_up=bool(result.get("cleaned_up", True)),
            runtime_mode=self.runtime_name,
            is_simulated=False,
        )

    async def get_vm_status(self, host_vm_id: str) -> RuntimeStatusResult | None:
        """Inspect VM status via the Host Agent."""
        result = await self._client.get_vm_status(host_vm_id)
        if result is None:
            return None
        return RuntimeStatusResult(
            host_vm_id=host_vm_id,
            state=str(result.get("status", "unknown")),
            runtime_mode=self.runtime_name,
            is_simulated=False,
        )

    async def execute_command(self, request: RuntimeExecuteRequest) -> RuntimeExecuteResult:
        """Execute a bounded command inside a Firecracker VM via the Host Agent."""
        host_vm_id = request.host_vm_id or f"fc-{request.vm_id}"
        result = await self._client.execute_command(
            host_vm_id,
            {
                "execution_id": str(request.execution_id),
                "command": request.command,
                "timeout_seconds": request.timeout_seconds,
                "max_output_bytes": request.max_output_bytes,
            },
            timeout_seconds=request.timeout_seconds,
            request_id=request.request_id,
        )
        return RuntimeExecuteResult(
            status=str(result.get("status", "failed")),
            exit_code=result.get("exit_code"),
            stdout=str(result.get("stdout", "")),
            stderr=str(result.get("stderr", "")),
            duration_ms=int(result.get("duration_ms", 0)),
            truncated=bool(result.get("truncated", False)),
            runtime_mode=self.runtime_name,
            is_simulated=False,
        )

    async def cancel_execution(self, request: RuntimeCancelRequest) -> RuntimeCancelResult:
        """Cancel an in-flight execution inside a Firecracker VM via the Host Agent."""
        host_vm_id = request.host_vm_id or f"fc-{request.vm_id}"
        result = await self._client.cancel_execution(
            host_vm_id,
            str(request.execution_id),
            request_id=request.request_id,
        )
        return RuntimeCancelResult(cancelled=bool(result.get("found", False)))
