"""Audit logging service for security and operational events."""

from sqlalchemy.orm import Session

from app.core.logging import request_id_ctx
from app.db.models import AuditLog


def record_audit_log(
    db: Session,
    *,
    action: str,
    resource_type: str,
    owner_id: str | None = None,
    resource_id: str | None = None,
    ip_address: str | None = None,
    details: dict | None = None,
) -> AuditLog:
    """Persist an audit log record within the caller's transaction."""
    entry = AuditLog(
        owner_id=owner_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        ip_address=ip_address,
        request_id=request_id_ctx.get(None),
        details=details,
    )
    db.add(entry)
    return entry
