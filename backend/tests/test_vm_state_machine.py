"""Tests for the VM lifecycle state machine and transactional event persistence."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.exceptions import AppError
from app.db.models.user import User
from app.db.models.vm import Vm, VmEvent
from app.db.session import create_engine_and_sessionmaker
from app.modules.vms.state_machine import (
    ALLOWED_VM_TRANSITIONS,
    transition_vm_state,
    validate_vm_transition,
)

pytestmark = pytest.mark.usefixtures("clean_state")

ALL_STATES = tuple(ALLOWED_VM_TRANSITIONS.keys())


@pytest.mark.parametrize(
    ("from_status", "to_status"),
    [(src, dst) for src, targets in ALLOWED_VM_TRANSITIONS.items() for dst in sorted(targets)],
)
def test_all_allowed_transitions_accepted(from_status: str, to_status: str) -> None:
    """Every transition defined in architecture.md §6.1 is permitted."""
    validate_vm_transition(from_status, to_status)


@pytest.mark.parametrize(
    ("from_status", "to_status"),
    [
        (src, dst)
        for src in ALL_STATES
        for dst in ALL_STATES
        if dst not in ALLOWED_VM_TRANSITIONS[src]
    ],
)
def test_all_invalid_transitions_rejected(from_status: str, to_status: str) -> None:
    """Every transition outside architecture.md §6.1 raises 409 INVALID_STATE_TRANSITION."""
    with pytest.raises(AppError) as exc:
        validate_vm_transition(from_status, to_status)
    assert exc.value.status_code == 409
    assert exc.value.code == "INVALID_STATE_TRANSITION"


async def test_transition_updates_vm_and_persists_event_atomically(
    test_settings: Settings,
) -> None:
    """transition_vm_state updates status/timestamps and inserts VmEvent in one transaction."""
    engine, session_factory = create_engine_and_sessionmaker(test_settings)
    try:
        async with session_factory() as db:
            user = User(email="sm@example.com", password_hash="hash")
            db.add(user)
            await db.flush()

            now = datetime.now(UTC)
            vm = Vm(
                user_id=user.id,
                profile_id=UUID("11111111-1111-4111-8111-111111111101"),
                image_id=UUID("22222222-2222-4222-8222-222222222201"),
                status="queued",
                idempotency_key="sm-test-1",
                requested_at=now,
                expires_at=now + timedelta(seconds=600),
            )
            db.add(vm)
            await db.flush()

            await transition_vm_state(db, vm, "provisioning", host_vm_id="mock-1")
            await transition_vm_state(db, vm, "starting")
            await transition_vm_state(db, vm, "ready")
            await transition_vm_state(db, vm, "stopping")
            await transition_vm_state(db, vm, "stopped")
            await db.commit()

            events = (
                await db.scalars(
                    select(VmEvent).where(VmEvent.vm_id == vm.id).order_by(VmEvent.created_at.asc())
                )
            ).all()
            assert [(e.from_status, e.to_status) for e in events] == [
                ("queued", "provisioning"),
                ("provisioning", "starting"),
                ("starting", "ready"),
                ("ready", "stopping"),
                ("stopping", "stopped"),
            ]
            assert vm.provisioning_started_at is not None
            assert vm.ready_at is not None
            assert vm.stopped_at is not None
    finally:
        await engine.dispose()
