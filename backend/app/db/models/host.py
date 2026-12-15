"""Compute host and host heartbeat ORM models."""

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    desc,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.db.models.vm import Vm


class Host(Base):
    """Registered Linux/KVM compute host running a Host Agent."""

    __tablename__ = "hosts"
    __table_args__ = (
        CheckConstraint(
            "status IN ('online', 'offline', 'draining', 'maintenance')",
            name="status_valid",
        ),
        CheckConstraint("total_vcpu > 0", name="total_vcpu_positive"),
        CheckConstraint("total_memory_mb > 0", name="total_memory_positive"),
        CheckConstraint("reserved_vcpu >= 0", name="reserved_vcpu_non_negative"),
        CheckConstraint("reserved_memory_mb >= 0", name="reserved_memory_non_negative"),
        CheckConstraint("reserved_vcpu <= total_vcpu", name="reserved_vcpu_within_total"),
        CheckConstraint(
            "reserved_memory_mb <= total_memory_mb", name="reserved_memory_within_total"
        ),
        Index("ix_hosts_status_heartbeat", "status", "last_heartbeat_at"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    agent_identity: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    total_vcpu: Mapped[int] = mapped_column(Integer, nullable=False)
    total_memory_mb: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reserved_vcpu: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    reserved_memory_mb: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    firecracker_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    kernel_version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    vms: Mapped[list["Vm"]] = relationship(back_populates="host")
    heartbeats: Mapped[list["HostHeartbeat"]] = relationship(
        back_populates="host", cascade="all, delete-orphan", passive_deletes=True
    )
    credentials: Mapped[list["HostAgentCredential"]] = relationship(
        back_populates="host", cascade="all, delete-orphan", passive_deletes=True
    )


class HostHeartbeat(Base):
    """Time-series operational heartbeat reported by a Host Agent."""

    __tablename__ = "host_heartbeats"
    __table_args__ = (
        CheckConstraint("available_vcpu >= 0", name="available_vcpu_non_negative"),
        CheckConstraint("available_memory_mb >= 0", name="available_memory_non_negative"),
        CheckConstraint("running_vm_count >= 0", name="running_vm_count_non_negative"),
        Index("ix_host_heartbeats_host_reported", "host_id", desc("reported_at")),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    host_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hosts.id", ondelete="CASCADE"),
        nullable=False,
    )
    available_vcpu: Mapped[int] = mapped_column(Integer, nullable=False)
    available_memory_mb: Mapped[int] = mapped_column(BigInteger, nullable=False)
    running_vm_count: Mapped[int] = mapped_column(Integer, nullable=False)
    reported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    host: Mapped["Host"] = relationship(back_populates="heartbeats")


class HostAgentCredential(Base):
    """Per-host revocable bearer or scoped bootstrap credential for a Host Agent."""

    __tablename__ = "host_agent_credentials"
    __table_args__ = (
        CheckConstraint(
            "credential_type IN ('bootstrap', 'agent')",
            name="credential_type_valid",
        ),
        CheckConstraint(
            "credential_type != 'agent' OR host_id IS NOT NULL",
            name="agent_credential_requires_host",
        ),
        Index("ix_host_creds_host_type", "host_id", "credential_type"),
        Index("ix_host_creds_identity_type", "agent_identity", "credential_type"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    host_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hosts.id", ondelete="CASCADE"),
        nullable=True,
    )
    agent_identity: Mapped[str] = mapped_column(String(100), nullable=False)
    credential_type: Mapped[str] = mapped_column(String(20), nullable=False)
    token_prefix: Mapped[str] = mapped_column(String(24), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    host: Mapped["Host | None"] = relationship(back_populates="credentials")
