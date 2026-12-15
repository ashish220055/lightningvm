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
    credential_id: UUID | None = None
    agent_token: str | None = None


class IssueBootstrapCredentialRequest(BaseModel):
    """Operator request to mint a one-time scoped bootstrap token for an agent identity."""

    agent_identity: str = Field(min_length=1, max_length=100)
    expires_in_minutes: int = Field(default=60, ge=1, le=1440)


class IssueHostCredentialRequest(BaseModel):
    """Operator request to issue or rotate a per-host agent credential."""

    expires_in_days: int | None = Field(default=90, ge=1, le=365)


class HostCredentialMetadataResponse(BaseModel):
    """Metadata for a stored host credential (raw secret never returned here)."""

    id: UUID
    host_id: UUID | None
    agent_identity: str
    credential_type: Literal["bootstrap", "agent"]
    token_prefix: str
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None
    created_at: datetime


class HostCredentialIssuedResponse(HostCredentialMetadataResponse):
    """One-time credential creation/rotation response including the raw secret."""

    token: str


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


class HostStatusUpdateRequest(BaseModel):
    """Operational host status transition payload."""

    status: Literal["online", "offline", "draining", "maintenance"]


class HostSummaryResponse(BaseModel):
    """Host capacity and operational health summary."""

    id: UUID
    name: str
    agent_identity: str
    status: str
    total_vcpu: int
    total_memory_mb: int
    reserved_vcpu: int
    reserved_memory_mb: int
    last_heartbeat_at: datetime | None
