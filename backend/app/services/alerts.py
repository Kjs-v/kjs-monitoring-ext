from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.models import Alert, AuditLog


async def raise_alert(
    db: AsyncSession,
    type_: str,
    *,
    employee_id: int | None = None,
    device_id: int | None = None,
    data: dict[str, Any] | None = None,
    dedupe: bool = True,
) -> Alert | None:
    """Create an alert unless an unresolved one of the same type already exists for the same target."""
    if dedupe:
        existing = await db.scalar(
            select(Alert).where(
                Alert.type == type_,
                Alert.resolved_at.is_(None),
                Alert.device_id.is_(device_id) if device_id is None else Alert.device_id == device_id,
                Alert.employee_id.is_(employee_id) if employee_id is None else Alert.employee_id == employee_id,
            )
        )
        if existing:
            return None
    alert = Alert(type=type_, employee_id=employee_id, device_id=device_id, data=data)
    db.add(alert)
    return alert


async def resolve_alerts(db: AsyncSession, type_: str, *, device_id: int | None = None, employee_id: int | None = None) -> None:
    q = select(Alert).where(Alert.type == type_, Alert.resolved_at.is_(None))
    if device_id is not None:
        q = q.where(Alert.device_id == device_id)
    if employee_id is not None:
        q = q.where(Alert.employee_id == employee_id)
    for a in (await db.scalars(q)).all():
        a.resolved_at = utcnow()


def audit(
    db: AsyncSession, actor: str, action: str, target: str | None = None, ip: str | None = None, data: dict | None = None
) -> None:
    db.add(AuditLog(actor=actor, action=action, target=target, ip=ip, data=data))
