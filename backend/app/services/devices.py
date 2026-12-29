"""Removing a laptop, and taking that back."""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.models import Alert, Device, DeviceState, Employee
from app.services.alerts import audit
from app.services.attendance import LOOK_AHEAD, attendance_state, release_locks, state_message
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


class RestoreError(Exception):
    """Why this laptop can't be restored, as shown to the admin."""


async def restore_device(db: AsyncSession, device: Device, actor: str, ip: str | None = None, via: str | None = None) -> Device:
    """Take a removal back: the laptop's own token works again, so nothing is installed on it, and its records go on.
    It comes back without a lock. Nothing is sent: it has no connection now and asks by itself (an agent whose token
    was refused tries again at its next heartbeat, or within 10 minutes)."""
    emp = await db.get(Employee, device.employee_id)
    await release_locks(db, device, utcnow())  # one removed before removing released them; locks first: decide()'s order
    await db.flush()
    await db.refresh(device, with_for_update=True)
    if device.revoked_at is None:
        raise RestoreError("This laptop is not removed.")
    if emp.status != "active":
        raise RestoreError(f"{emp.name}'s account is not active. Activate it first.")
    # Added again since (also for someone else): the laptop has a new token, this entry could never connect.
    again = select(Device.id).where(
        Device.hostname == device.hostname, Device.id != device.id, Device.enrolled_at > device.enrolled_at
    )
    if await db.scalar(again.limit(1)) is not None:
        raise RestoreError("This laptop was added again after it was removed. Use its newer entry.")
    device.revoked_at = None
    device.state = await attendance_state(db, emp, utcnow() + LOOK_AHEAD)
    audit(db, actor, "restore_device", f"device:{device.id}", ip=ip, data={"via": via} if via else None)
    await db.commit()
    return device


async def notify_revoked(device: Device) -> None:
    try:  # lost (Redis down)? The laptop's own connection tells it within 2 minutes (api/ws.py)
        await hub.send(device.id, await state_message(device))
    except Exception:
        log.exception("state message not sent to removed device %s", device.id)
