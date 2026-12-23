"""审计日志助手。"""
from __future__ import annotations

from sqlalchemy.orm import Session

from .models import AuditLog, User


def audit(
    db: Session,
    action: str,
    *,
    user: User | None = None,
    username: str = "",
    resource: str = "",
    detail: dict | None = None,
    ip: str = "",
) -> None:
    db.add(
        AuditLog(
            user_id=user.id if user else None,
            username=user.username if user else username,
            action=action,
            resource=resource,
            detail=detail or {},
            ip=ip,
        )
    )
