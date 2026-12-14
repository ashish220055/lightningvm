"""Pydantic schemas for VM profiles."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class VmProfileResponse(BaseModel):
    """Approved microVM hardware profile preset."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    vcpu: int
    memory_mb: int
    disk_mb: int
    max_runtime_seconds: int
    max_execution_seconds: int
    enabled: bool
    created_at: datetime
