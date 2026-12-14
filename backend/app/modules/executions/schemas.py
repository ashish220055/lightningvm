"""Pydantic schemas for bounded guest command executions."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class CreateExecutionRequest(BaseModel):
    """Request payload for submitting a command to a ready VM."""

    command: str = Field(min_length=1)
    timeout_seconds: int = Field(default=10, ge=1)


class ExecutionAcceptedResponse(BaseModel):
    """HTTP 202 Accepted response for execution submission."""

    id: UUID
    vm_id: UUID
    status: str
    status_url: str
    created_at: datetime
    runtime_mode: str
    is_simulated: bool


class ExecutionDetailResponse(BaseModel):
    """Execution status, bounded output, exit code, and timing metadata."""

    id: UUID
    vm_id: UUID
    status: str
    command: str
    exit_code: int | None
    stdout: str | None
    stderr: str | None
    duration_ms: int | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    runtime_mode: str
    is_simulated: bool
