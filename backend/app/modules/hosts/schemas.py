"""Pydantic schemas for private Control Plane <-> Host Agent endpoints."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class HostRegisterRequest(BaseModel):
    """Host Agent startup registration payload."""

    name: str = Field(min_length=1, max_length=100)
    agent_identity: str = Field(min_length=1, max_length=100)
    total_vcpu: int = Field(gt=0)
    total_memory_mb: int = Field(gt=0)
    firecracker_version: str | None = Field(default=None, max_length=50)
    kernel_version: str | None = Field(default=None, max_length=100)


class HostRegisterResponse(BaseModel):
    """Registration acknowledgement returned to the Host Agent."""

    host_id: UUID
    name: str
    agent_identity: str
    status: str
    heartbeat_interval_seconds: int


class HostHeartbeatRequest(BaseModel):
    """Periodic host capacity and running-VM heartbeat."""

    available_vcpu: int = Field(ge=0)
    available_memory_mb: int = Field(ge=0)
    running_vm_count: int = Field(ge=0)


class HostHeartbeatResponse(BaseModel):
    """Heartbeat acknowledgement."""

    status: Literal["ok"] = "ok"
    host_id: UUID
    recorded_at: datetime


class HostReconcileRequest(BaseModel):
    """Host Agent local VM inventory reported for startup reconciliation."""

    active_host_vm_ids: list[str] = Field(default_factory=list)


class HostReconcileResponse(BaseModel):
    """Summary of VMs reconciled as missing/stopped after a host restart."""

    host_id: UUID
    reconciled_missing_vm_ids: list[UUID]
