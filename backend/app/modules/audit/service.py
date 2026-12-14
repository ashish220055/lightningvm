"""Audit log persistence service with secret sanitization."""

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import sanitize_log_data
from app.db.models.audit import AuditLog


async def record_audit_event(
    db: AsyncSession,
    *,
    action: str,
    resource_type: str,
    user_id: UUID | None = None,
    resource_id: UUID | None = None,
    details: dict[str, Any] | None = None,
    source_ip: str | None = None,
    commit: bool = False,
) -> AuditLog:
    """Append a sanitized audit event to the audit_logs table."""
    sanitized_details = sanitize_log_data(details or {})
    entry = AuditLog(
        user_id=user_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        details=sanitized_details,
        source_ip=source_ip,
    )
    db.add(entry)
    if commit:
        await db.commit()
        await db.refresh(entry)
    return entry
