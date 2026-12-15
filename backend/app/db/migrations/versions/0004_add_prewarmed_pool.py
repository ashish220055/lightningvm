"""Add prewarmed_vms table for fast warm microVM pool checkout

Revision ID: 0004_add_prewarmed_pool
Revises: 0003_add_vm_capacity_reserved
Create Date: 2026-12-15 19:55:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0004_add_prewarmed_pool"
down_revision: str | Sequence[str] | None = "0003_add_vm_capacity_reserved"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create prewarmed_vms table and indexes."""
    op.create_table(
        "prewarmed_vms",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("profile_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("image_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("host_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("host_vm_id", sa.String(length=128), nullable=True),
        sa.Column(
            "status", sa.String(length=30), server_default=sa.text("'warming'"), nullable=False
        ),
        sa.Column(
            "capacity_reserved",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("claimed_vm_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('warming', 'ready', 'claimed', 'retired')",
            name=op.f("ck_prewarmed_vms_prewarmed_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["claimed_vm_id"],
            ["vms.id"],
            name=op.f("fk_prewarmed_vms_claimed_vm_id_vms"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["host_id"],
            ["hosts.id"],
            name=op.f("fk_prewarmed_vms_host_id_hosts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["image_id"],
            ["vm_images.id"],
            name=op.f("fk_prewarmed_vms_image_id_vm_images"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["vm_profiles.id"],
            name=op.f("fk_prewarmed_vms_profile_id_vm_profiles"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_prewarmed_vms")),
    )
    op.create_index(
        op.f("ix_prewarmed_pool_lookup"),
        "prewarmed_vms",
        ["profile_id", "image_id", "status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_prewarmed_host_status"),
        "prewarmed_vms",
        ["host_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    """Drop prewarmed_vms table."""
    op.drop_index(op.f("ix_prewarmed_host_status"), table_name="prewarmed_vms")
    op.drop_index(op.f("ix_prewarmed_pool_lookup"), table_name="prewarmed_vms")
    op.drop_table("prewarmed_vms")
