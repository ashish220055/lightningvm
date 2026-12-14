"""Seed initial approved VM profiles and VM images

Revision ID: 0002_seed_profiles_and_images
Revises: 0001_initial_schema
Create Date: 2026-12-15 00:05:00

"""

from collections.abc import Sequence
from uuid import UUID

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0002_seed_profiles_and_images"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SEED_PROFILES = [
    {
        "id": UUID("11111111-1111-4111-8111-111111111101"),
        "name": "small",
        "vcpu": 1,
        "memory_mb": 256,
        "disk_mb": 512,
        "max_runtime_seconds": 1800,
        "max_execution_seconds": 30,
        "enabled": True,
    },
    {
        "id": UUID("11111111-1111-4111-8111-111111111102"),
        "name": "medium",
        "vcpu": 2,
        "memory_mb": 512,
        "disk_mb": 1024,
        "max_runtime_seconds": 3600,
        "max_execution_seconds": 60,
        "enabled": True,
    },
]

_SEED_IMAGES = [
    {
        "id": UUID("22222222-2222-4222-8222-222222222201"),
        "name": "python-slim-v1",
        "version": "1.0.0",
        "kernel_digest": "sha256:0000000000000000000000000000000000000000000000000000000000000001",
        "rootfs_digest": "sha256:0000000000000000000000000000000000000000000000000000000000000002",
        "architecture": "x86_64",
        "enabled": True,
    },
]


def upgrade() -> None:
    """Idempotently seed baseline profiles and images without overwriting operator edits."""
    vm_profiles_table = sa.table(
        "vm_profiles",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("name", sa.String),
        sa.column("vcpu", sa.SmallInteger),
        sa.column("memory_mb", sa.Integer),
        sa.column("disk_mb", sa.Integer),
        sa.column("max_runtime_seconds", sa.Integer),
        sa.column("max_execution_seconds", sa.Integer),
        sa.column("enabled", sa.Boolean),
    )
    for profile in _SEED_PROFILES:
        stmt = (
            postgresql.insert(vm_profiles_table)
            .values(**profile)
            .on_conflict_do_nothing(index_elements=["name"])
        )
        op.execute(stmt)

    vm_images_table = sa.table(
        "vm_images",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("name", sa.String),
        sa.column("version", sa.String),
        sa.column("kernel_digest", sa.String),
        sa.column("rootfs_digest", sa.String),
        sa.column("architecture", sa.String),
        sa.column("enabled", sa.Boolean),
    )
    for image in _SEED_IMAGES:
        stmt = (
            postgresql.insert(vm_images_table)
            .values(**image)
            .on_conflict_do_nothing(index_elements=["name", "version"])
        )
        op.execute(stmt)


def downgrade() -> None:
    """Remove only the baseline seeded rows if not referenced by VMs."""
    op.execute(
        sa.text("DELETE FROM vm_images WHERE id IN ('22222222-2222-4222-8222-222222222201')")
    )
    op.execute(
        sa.text(
            "DELETE FROM vm_profiles WHERE id IN ("
            "'11111111-1111-4111-8111-111111111101', "
            "'11111111-1111-4111-8111-111111111102'"
            ")"
        )
    )
