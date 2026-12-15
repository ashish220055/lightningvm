"""Prewarmed VM pool ORM model for fast microVM checkout."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PrewarmedVm(Base):
    """Pre-booted microVM held in the warm pool before user assignment."""

    __tablename__ = "prewarmed_vms"
    __table_args__ = (
        CheckConstraint(
            "status IN ('warming', 'ready', 'claimed', 'retired')",
            name="prewarmed_status_valid",
        ),
        Index("ix_prewarmed_pool_lookup", "profile_id", "image_id", "status"),
        Index("ix_prewarmed_host_status", "host_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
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
    host_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hosts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    host_vm_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, server_default=text("'warming'")
    )
    capacity_reserved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    claimed_vm_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("vms.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
