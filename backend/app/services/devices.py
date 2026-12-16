"""Removing a laptop."""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.models import Alert, Device, DeviceState
from app.services.alerts import audit
from app.services.attendance import release_locks, state_message
from app.services.realtime import hub

log = logging.getLogger(__name__)


async def revoke_device(
    db: AsyncSession,
    device: Device,
    actor: str,
    ip: str | None = None,
    via: str | None = None,
    now: datetime | None = None,
    commit: bool = True,
) -> bool:
    """Remove a laptop (the dashboard, the CRM, or the person left): its locks are released (nobody can decide about
    a laptop that is gone), waiting requests and its open alerts are closed, and its state is OFF_DUTY (a saved
    "locked" would keep the lock screen up with nobody able to open it). Also for one removed before this existed
    that is still locked. Returns True if anything changed. With commit=False the caller commits and then calls
    notify_revoked()."""
    changed = device.revoked_at is None or device.state != DeviceState.OFF_DUTY
    if changed:
        now = now or utcnow()
        await release_locks(db, device, now)  # locks first: decide()'s order
        device.state = DeviceState.OFF_DUTY
        device.revoked_at = device.revoked_at or now
        for a in (await db.scalars(select(Alert).where(Alert.device_id == device.id, Alert.resolved_at.is_(None)))).all():
            a.resolved_at = now
        audit(db, actor, "revoke_device", f"device:{device.id}", ip=ip, data={"via": via} if via else None)
        if commit:
            await db.commit()
    if commit:
        await notify_revoked(device)
    return changed


async def notify_revoked(device: Device) -> None:
    try:  # lost (Redis down)? The laptop's own connection tells it within 2 minutes (api/ws.py)
        await hub.send(device.id, await state_message(device))
    except Exception:
        log.exception("state message not sent to removed device %s", device.id)
