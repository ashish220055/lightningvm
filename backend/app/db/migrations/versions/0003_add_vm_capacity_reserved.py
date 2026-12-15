"""Add capacity_reserved tracking flag on vms for exact-once capacity release

Revision ID: 0003_add_vm_capacity_reserved
Revises: 0002_seed_profiles_and_images
Create Date: 2026-12-15 17:16:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_add_vm_capacity_reserved"
down_revision: str | Sequence[str] | None = "0002_seed_profiles_and_images"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add capacity_reserved boolean flag to vms."""
    op.add_column(
        "vms",
        sa.Column(
            "capacity_reserved",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    """Drop capacity_reserved column from vms."""
    op.drop_column("vms", "capacity_reserved")
