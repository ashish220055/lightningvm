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
