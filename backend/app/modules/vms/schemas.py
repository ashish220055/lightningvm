"""Pydantic schemas for VM lifecycle APIs."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CreateVmRequest(BaseModel):
    """Request payload for creating a microVM."""

    profile: str = Field(min_length=1, max_length=64)
    image: str = Field(min_length=1, max_length=150)
    ttl_seconds: int | None = Field(default=None, ge=1)


class VmAcceptedResponse(BaseModel):
    """HTTP 202 Accepted response for async VM creation or deletion."""

    id: UUID
    status: str
    status_url: str
    created_at: datetime
    runtime_mode: str
    is_simulated: bool


class VmDetailResponse(BaseModel):
    """Detailed VM status and lifecycle timestamps."""

    id: UUID
    status: str
    profile: str
    image: str
    host_id: UUID | None
    host_vm_id: str | None
    requested_at: datetime
    provisioning_started_at: datetime | None
    ready_at: datetime | None
    stopped_at: datetime | None
    expires_at: datetime
    failure_code: str | None
    failure_message: str | None
    created_at: datetime
    updated_at: datetime
    runtime_mode: str
    is_simulated: bool


class VmListResponse(BaseModel):
    """Cursor-paginated VM list response."""

    items: list[VmDetailResponse]
    next_cursor: str | None = None


class VmEventResponse(BaseModel):
    """Lifecycle event timeline entry for a VM."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    vm_id: UUID
    event_type: str
    from_status: str | None
    to_status: str | None
    details: dict[str, Any]
    created_at: datetime
