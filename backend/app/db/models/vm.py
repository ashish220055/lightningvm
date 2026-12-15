"""VM profile, image, lifecycle, and event ORM models."""

from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    desc,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.db.models.execution import Execution
    from app.db.models.host import Host
    from app.db.models.user import User


class VmProfile(Base):
    """Server-managed microVM resource preset."""

    __tablename__ = "vm_profiles"
    __table_args__ = (
        CheckConstraint("vcpu > 0", name="vcpu_positive"),
        CheckConstraint("memory_mb > 0", name="memory_mb_positive"),
        CheckConstraint("disk_mb > 0", name="disk_mb_positive"),
        CheckConstraint("max_runtime_seconds > 0", name="max_runtime_seconds_positive"),
        CheckConstraint("max_execution_seconds > 0", name="max_execution_seconds_positive"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    vcpu: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    memory_mb: Mapped[int] = mapped_column(Integer, nullable=False)
    disk_mb: Mapped[int] = mapped_column(Integer, nullable=False)
    max_runtime_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    max_execution_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    vms: Mapped[list["Vm"]] = relationship(back_populates="profile")


class VmImage(Base):
    """Approved immutable kernel/rootfs image metadata."""

    __tablename__ = "vm_images"
    __table_args__ = (UniqueConstraint("name", "version", name="uq_vm_images_name_version"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    version: Mapped[str] = mapped_column(String(50), nullable=False)
    kernel_digest: Mapped[str] = mapped_column(String(128), nullable=False)
    rootfs_digest: Mapped[str] = mapped_column(String(128), nullable=False)
    architecture: Mapped[str] = mapped_column(String(30), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    vms: Mapped[list["Vm"]] = relationship(back_populates="image")


class Vm(Base):
    """Durable microVM lifecycle record."""

    __tablename__ = "vms"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'provisioning', 'starting', 'ready', "
            "'stopping', 'stopped', 'expired', 'failed')",
            name="status_valid",
        ),
        CheckConstraint("expires_at > requested_at", name="expires_after_requested"),
        CheckConstraint(
            "ready_at IS NULL OR ready_at >= requested_at",
            name="ready_after_requested",
        ),
        UniqueConstraint("user_id", "idempotency_key", name="uq_vms_user_idempotency"),
        Index("ix_vms_user_created", "user_id", desc("created_at")),
        Index("ix_vms_host_status", "host_id", "status"),
        Index("ix_vms_status_expires", "status", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    profile_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("vm_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    image_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("vm_images.id", ondelete="RESTRICT"),
        nullable=False,
    )
    host_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hosts.id", ondelete="RESTRICT"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    host_vm_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    capacity_reserved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    provisioning_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    failure_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    failure_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    user: Mapped["User"] = relationship(back_populates="vms")
    profile: Mapped["VmProfile"] = relationship(back_populates="vms")
    image: Mapped["VmImage"] = relationship(back_populates="vms")
    host: Mapped["Host | None"] = relationship(back_populates="vms")
    executions: Mapped[list["Execution"]] = relationship(back_populates="vm")
    events: Mapped[list["VmEvent"]] = relationship(back_populates="vm")


class VmEvent(Base):
    """Append-only lifecycle event record for a VM."""

    __tablename__ = "vm_events"
    __table_args__ = (Index("ix_vm_events_vm_created", "vm_id", "created_at"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    vm_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("vms.id", ondelete="RESTRICT"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(60), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    vm: Mapped["Vm"] = relationship(back_populates="events")
