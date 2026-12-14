"""Normative VM lifecycle state machine and transactional event writer."""

from datetime import UTC, datetime
from typing import Any

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.core.logging import redact_string, sanitize_log_data
from app.db.models.vm import Vm, VmEvent
from app.modules.metrics.service import VM_TRANSITIONS_TOTAL

ALLOWED_VM_TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"provisioning", "failed"}),
    "provisioning": frozenset({"starting", "failed"}),
    "starting": frozenset({"ready", "failed"}),
    "ready": frozenset({"stopping", "expired", "failed"}),
    "stopping": frozenset({"stopped", "failed"}),
    "expired": frozenset({"stopped"}),
    "failed": frozenset({"stopped"}),
    "stopped": frozenset(),
}


def validate_vm_transition(from_status: str, to_status: str) -> None:
    """Validate that a VM lifecycle state transition is permitted."""
    allowed = ALLOWED_VM_TRANSITIONS.get(from_status)
    if allowed is None or to_status not in allowed:
        raise AppError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot transition VM from '{from_status}' to '{to_status}'",
            status_code=status.HTTP_409_CONFLICT,
        )


async def transition_vm_state(
    db: AsyncSession,
    vm: Vm,
    to_status: str,
    *,
    event_type: str | None = None,
    details: dict[str, Any] | None = None,
    host_vm_id: str | None = None,
    failure_code: str | None = None,
    failure_message: str | None = None,
) -> VmEvent:
    """Apply a validated VM status transition and append a VmEvent in the same transaction."""
    previous_status = vm.status
    validate_vm_transition(previous_status, to_status)

    now = datetime.now(UTC)
    vm.status = to_status

    if to_status == "provisioning" and vm.provisioning_started_at is None:
        vm.provisioning_started_at = now
    elif to_status == "ready" and vm.ready_at is None:
        vm.ready_at = now
    elif to_status == "stopped" and vm.stopped_at is None:
        vm.stopped_at = now

    if host_vm_id is not None:
        vm.host_vm_id = host_vm_id
    if failure_code is not None:
        vm.failure_code = failure_code
    if failure_message is not None:
        vm.failure_message = redact_string(failure_message)

    event = VmEvent(
        vm_id=vm.id,
        event_type=event_type or f"vm.{to_status}",
        from_status=previous_status,
        to_status=to_status,
        details=sanitize_log_data(details or {}),
    )
    db.add(event)

    VM_TRANSITIONS_TOTAL.labels(from_status=previous_status, to_status=to_status).inc()
    return event
