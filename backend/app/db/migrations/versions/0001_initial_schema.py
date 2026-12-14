"""Create initial LightningVM schema

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-14 23:45:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001_initial_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create tables, constraints, and indexes following database_design.md §9 order."""
    # 1. users
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.String(length=30), server_default="user", nullable=False),
        sa.Column("status", sa.String(length=20), server_default="active", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("status IN ('active', 'suspended')", name=op.f("ck_users_status_valid")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
    )
    op.create_index("ix_users_email_lower", "users", [sa.text("lower(email)")], unique=True)

    # 2. api_keys
    op.create_table(
        "api_keys",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("key_prefix", sa.String(length=16), nullable=False),
        sa.Column("key_hash", sa.Text(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_api_keys_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_api_keys")),
        sa.UniqueConstraint("key_hash", name=op.f("uq_api_keys_key_hash")),
    )
    op.create_index("ix_api_keys_user_revoked", "api_keys", ["user_id", "revoked_at"], unique=False)

    # 3. vm_profiles
    op.create_table(
        "vm_profiles",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("vcpu", sa.SmallInteger(), nullable=False),
        sa.Column("memory_mb", sa.Integer(), nullable=False),
        sa.Column("disk_mb", sa.Integer(), nullable=False),
        sa.Column("max_runtime_seconds", sa.Integer(), nullable=False),
        sa.Column("max_execution_seconds", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("vcpu > 0", name=op.f("ck_vm_profiles_vcpu_positive")),
        sa.CheckConstraint("memory_mb > 0", name=op.f("ck_vm_profiles_memory_mb_positive")),
        sa.CheckConstraint("disk_mb > 0", name=op.f("ck_vm_profiles_disk_mb_positive")),
        sa.CheckConstraint(
            "max_runtime_seconds > 0", name=op.f("ck_vm_profiles_max_runtime_seconds_positive")
        ),
        sa.CheckConstraint(
            "max_execution_seconds > 0", name=op.f("ck_vm_profiles_max_execution_seconds_positive")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vm_profiles")),
        sa.UniqueConstraint("name", name=op.f("uq_vm_profiles_name")),
    )

    # 4. vm_images
    op.create_table(
        "vm_images",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("version", sa.String(length=50), nullable=False),
        sa.Column("kernel_digest", sa.String(length=128), nullable=False),
        sa.Column("rootfs_digest", sa.String(length=128), nullable=False),
        sa.Column("architecture", sa.String(length=30), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vm_images")),
        sa.UniqueConstraint("name", "version", name="uq_vm_images_name_version"),
    )

    # 5. hosts
    op.create_table(
        "hosts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("agent_identity", sa.String(length=100), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("total_vcpu", sa.Integer(), nullable=False),
        sa.Column("total_memory_mb", sa.BigInteger(), nullable=False),
        sa.Column("reserved_vcpu", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "reserved_memory_mb", sa.BigInteger(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("firecracker_version", sa.String(length=50), nullable=True),
        sa.Column("kernel_version", sa.String(length=100), nullable=True),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('online', 'offline', 'draining', 'maintenance')",
            name=op.f("ck_hosts_status_valid"),
        ),
        sa.CheckConstraint("total_vcpu > 0", name=op.f("ck_hosts_total_vcpu_positive")),
        sa.CheckConstraint("total_memory_mb > 0", name=op.f("ck_hosts_total_memory_positive")),
        sa.CheckConstraint("reserved_vcpu >= 0", name=op.f("ck_hosts_reserved_vcpu_non_negative")),
        sa.CheckConstraint(
            "reserved_memory_mb >= 0", name=op.f("ck_hosts_reserved_memory_non_negative")
        ),
        sa.CheckConstraint(
            "reserved_vcpu <= total_vcpu", name=op.f("ck_hosts_reserved_vcpu_within_total")
        ),
        sa.CheckConstraint(
            "reserved_memory_mb <= total_memory_mb",
            name=op.f("ck_hosts_reserved_memory_within_total"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_hosts")),
        sa.UniqueConstraint("agent_identity", name=op.f("uq_hosts_agent_identity")),
        sa.UniqueConstraint("name", name=op.f("uq_hosts_name")),
    )
    op.create_index(
        "ix_hosts_status_heartbeat", "hosts", ["status", "last_heartbeat_at"], unique=False
    )

    # 6. vms
    op.create_table(
        "vms",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("profile_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("image_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("host_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("host_vm_id", sa.String(length=128), nullable=True),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("provisioning_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("failure_code", sa.String(length=80), nullable=True),
        sa.Column("failure_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'provisioning', 'starting', 'ready', "
            "'stopping', 'stopped', 'expired', 'failed')",
            name=op.f("ck_vms_status_valid"),
        ),
        sa.CheckConstraint(
            "expires_at > requested_at",
            name=op.f("ck_vms_expires_after_requested"),
        ),
        sa.CheckConstraint(
            "ready_at IS NULL OR ready_at >= requested_at",
            name=op.f("ck_vms_ready_after_requested"),
        ),
        sa.ForeignKeyConstraint(
            ["host_id"], ["hosts.id"], name=op.f("fk_vms_host_id_hosts"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["image_id"],
            ["vm_images.id"],
            name=op.f("fk_vms_image_id_vm_images"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["vm_profiles.id"],
            name=op.f("fk_vms_profile_id_vm_profiles"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_vms_user_id_users"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vms")),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_vms_user_idempotency"),
    )
    op.create_index("ix_vms_host_status", "vms", ["host_id", "status"], unique=False)
    op.create_index("ix_vms_status_expires", "vms", ["status", "expires_at"], unique=False)
    op.create_index(
        "ix_vms_user_created", "vms", ["user_id", sa.text("created_at DESC")], unique=False
    )

    # 7. executions
    op.create_table(
        "executions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vm_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("command", sa.Text(), nullable=False),
        sa.Column("exit_code", sa.Integer(), nullable=True),
        sa.Column("stdout", sa.Text(), nullable=True),
        sa.Column("stderr", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'timed_out', 'cancelled')",
            name=op.f("ck_executions_status_valid"),
        ),
        sa.CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0",
            name=op.f("ck_executions_duration_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_executions_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["vm_id"], ["vms.id"], name=op.f("fk_executions_vm_id_vms"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_executions")),
    )
    op.create_index(
        "ix_executions_user_created",
        "executions",
        ["user_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_executions_vm_created",
        "executions",
        ["vm_id", sa.text("created_at DESC")],
        unique=False,
    )

    # 8. host_heartbeats
    op.create_table(
        "host_heartbeats",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("host_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("available_vcpu", sa.Integer(), nullable=False),
        sa.Column("available_memory_mb", sa.BigInteger(), nullable=False),
        sa.Column("running_vm_count", sa.Integer(), nullable=False),
        sa.Column(
            "reported_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "available_vcpu >= 0", name=op.f("ck_host_heartbeats_available_vcpu_non_negative")
        ),
        sa.CheckConstraint(
            "available_memory_mb >= 0",
            name=op.f("ck_host_heartbeats_available_memory_non_negative"),
        ),
        sa.CheckConstraint(
            "running_vm_count >= 0", name=op.f("ck_host_heartbeats_running_vm_count_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["host_id"],
            ["hosts.id"],
            name=op.f("fk_host_heartbeats_host_id_hosts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_host_heartbeats")),
    )
    op.create_index(
        "ix_host_heartbeats_host_reported",
        "host_heartbeats",
        ["host_id", sa.text("reported_at DESC")],
        unique=False,
    )

    # 9. vm_events
    op.create_table(
        "vm_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vm_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_type", sa.String(length=60), nullable=False),
        sa.Column("from_status", sa.String(length=20), nullable=True),
        sa.Column("to_status", sa.String(length=20), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["vm_id"], ["vms.id"], name=op.f("fk_vm_events_vm_id_vms"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vm_events")),
    )
    op.create_index("ix_vm_events_vm_created", "vm_events", ["vm_id", "created_at"], unique=False)

    # 10. audit_logs
    op.create_table(
        "audit_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("resource_type", sa.String(length=50), nullable=False),
        sa.Column("resource_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("source_ip", postgresql.INET(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_audit_logs_user_id_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_logs")),
    )
    op.create_index(
        "ix_audit_logs_resource_created",
        "audit_logs",
        ["resource_type", "resource_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_audit_logs_user_created",
        "audit_logs",
        ["user_id", sa.text("created_at DESC")],
        unique=False,
    )


def downgrade() -> None:
    """Drop all initial tables in reverse dependency order."""
    op.drop_index("ix_audit_logs_user_created", table_name="audit_logs")
    op.drop_index("ix_audit_logs_resource_created", table_name="audit_logs")
    op.drop_table("audit_logs")

    op.drop_index("ix_vm_events_vm_created", table_name="vm_events")
    op.drop_table("vm_events")

    op.drop_index("ix_host_heartbeats_host_reported", table_name="host_heartbeats")
    op.drop_table("host_heartbeats")

    op.drop_index("ix_executions_vm_created", table_name="executions")
    op.drop_index("ix_executions_user_created", table_name="executions")
    op.drop_table("executions")

    op.drop_index("ix_vms_user_created", table_name="vms")
    op.drop_index("ix_vms_status_expires", table_name="vms")
    op.drop_index("ix_vms_host_status", table_name="vms")
    op.drop_table("vms")

    op.drop_index("ix_hosts_status_heartbeat", table_name="hosts")
    op.drop_table("hosts")

    op.drop_table("vm_images")
    op.drop_table("vm_profiles")

    op.drop_index("ix_api_keys_user_revoked", table_name="api_keys")
    op.drop_table("api_keys")

    op.drop_index("ix_users_email_lower", table_name="users")
    op.drop_table("users")
