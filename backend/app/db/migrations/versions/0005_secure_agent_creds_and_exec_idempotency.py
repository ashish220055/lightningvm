"""Add per-host revocable agent credentials and durable execution idempotency

Revision ID: 0005_secure_agent_creds
Revises: 0004_add_prewarmed_pool
Create Date: 2026-12-16 00:05:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0005_secure_agent_creds"
down_revision: str | Sequence[str] | None = "0004_add_prewarmed_pool"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create host_agent_credentials table and add idempotency columns on executions."""
    op.create_table(
        "host_agent_credentials",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("host_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("agent_identity", sa.String(length=100), nullable=False),
        sa.Column("credential_type", sa.String(length=20), nullable=False),
        sa.Column("token_prefix", sa.String(length=24), nullable=False),
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "credential_type IN ('bootstrap', 'agent')",
            name=op.f("ck_host_agent_credentials_credential_type_valid"),
        ),
        sa.CheckConstraint(
            "credential_type != 'agent' OR host_id IS NOT NULL",
            name=op.f("ck_host_agent_credentials_agent_credential_requires_host"),
        ),
        sa.ForeignKeyConstraint(
            ["host_id"],
            ["hosts.id"],
            name=op.f("fk_host_agent_credentials_host_id_hosts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_host_agent_credentials")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_host_agent_credentials_token_hash")),
    )
    op.create_index(
        op.f("ix_host_creds_host_type"),
        "host_agent_credentials",
        ["host_id", "credential_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_host_creds_identity_type"),
        "host_agent_credentials",
        ["agent_identity", "credential_type"],
        unique=False,
    )

    op.add_column(
        "executions",
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "executions",
        sa.Column("request_payload_hash", sa.String(length=64), nullable=True),
    )
    op.create_unique_constraint(
        "uq_executions_vm_idempotency",
        "executions",
        ["vm_id", "idempotency_key"],
    )


def downgrade() -> None:
    """Drop execution idempotency columns and host_agent_credentials table."""
    op.drop_constraint("uq_executions_vm_idempotency", "executions", type_="unique")
    op.drop_column("executions", "request_payload_hash")
    op.drop_column("executions", "idempotency_key")
    op.drop_index(op.f("ix_host_creds_identity_type"), table_name="host_agent_credentials")
    op.drop_index(op.f("ix_host_creds_host_type"), table_name="host_agent_credentials")
    op.drop_table("host_agent_credentials")
