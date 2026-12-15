"""Pydantic schemas for user resource quotas."""

from pydantic import BaseModel


class QuotaSummaryResponse(BaseModel):
    """Per-user VM and execution resource limits and current usage."""

    active_vm_count: int
    max_concurrent_vms: int
    min_vm_ttl_seconds: int
    default_vm_ttl_seconds: int
    max_vm_ttl_seconds: int
    max_execution_command_bytes: int
    max_execution_output_bytes: int


class DashboardSummaryResponse(BaseModel):
    """User-visible aggregate VM, execution, and provisioning latency summary."""

    active_vm_count: int
    total_vm_count: int
    total_execution_count: int
    succeeded_execution_count: int
    failed_execution_count: int
    provisioning_latency_p50_ms: float | None
    provisioning_latency_p95_ms: float | None
    provisioning_sample_count: int
    runtime_mode: str
    is_simulated: bool
    compute_hosts_online: int = 1
    compute_hosts_total: int = 1
