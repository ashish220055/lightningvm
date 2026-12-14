"""Pydantic schemas for VM images."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class VmImageResponse(BaseModel):
    """Approved immutable microVM guest image metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    version: str
    kernel_digest: str
    rootfs_digest: str
    architecture: str
    enabled: bool
    created_at: datetime
