"""An admin locks or unlocks one laptop by hand. The laptop obeys it like any other lock (no new agent needed).

A lock made here (kind "admin") works at any time: also off duty, on a break and in a meeting. Checking out never
opens it, and only an owner / HR / IT account can (lock_engine.decide). Nobody locks or unlocks their own laptop.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.runtime_config import get_runtime_config
from app.models import AdminUser, Device, DeviceState, Employee, LockEvent, LockStatus, UnlockRequest
from app.services.alerts import audit, resolve_lock_alerts
from app.services.attendance import LOOK_AHEAD, attendance_state
from app.services.lock_engine import ADMIN_KIND, OPEN_STATUSES, LockError, lock_text
from app.services.realtime import hub

log = logging.getLogger(__name__)


async def _device(db: AsyncSession, device_id: int, admin: AdminUser, *, hold: bool = False) -> Device:
    device = await db.get(Device, device_id, with_for_update=hold or None, populate_existing=True)
    if device is None:
        raise LockError("laptop not found", 404)
    if device.revoked_at is not None:
        raise LockError("This laptop was removed.", 409)
    if admin.employee_id is not None and admin.employee_id == device.employee_id:
        raise LockError("You can't lock or unlock your own laptop. Ask another admin.", 409)
    return device


async def _push(db: AsyncSession, device: Device, lock: LockEvent | None) -> None:
    message = {"type": "state.changed", "state": device.state, "at": utcnow().isoformat()}
    if lock is not None:
        emp = await db.get(Employee, device.employee_id)
        cfg = get_runtime_config().effective(emp.department, emp.crm_employee_id)
        message |= {"lock_event_id": lock.id, "lock_message": lock_text(lock, cfg)}
    try:  # lost (Redis down)? It is saved: the laptop sees it at its next heartbeat.
        await hub.send(device.id, message)
    except Exception:
        log.exception("admin lock change not pushed to device %s", device.id)


async def lock_device(
    db: AsyncSession, device_id: int, admin: AdminUser, message: str | None, ip: str | None = None, via: str | None = None
) -> LockEvent:
    # Held until the commit: two admins at once, or the daily idle rule, must not both lock it.
    device = await _device(db, device_id, admin, hold=True)
    already = select(LockEvent.id).where(LockEvent.device_id == device.id, LockEvent.status.in_(OPEN_STATUSES)).limit(1)
    if await db.scalar(already):
        raise LockError("This laptop is already locked.", 409)
    now = utcnow()
    le = LockEvent(
        device_id=device.id,
        closed_at=now,
        reopened_at=now,
        working_gap_min=0,
        status=LockStatus.LOCKED,
        kind=ADMIN_KIND,
        message=(message or "").strip() or None,
    )
    db.add(le)
    device.state = DeviceState.LOCKED
    await db.flush()
    audit(
        db,
        f"admin:{admin.id}",
        "device_locked",
        f"device:{device.id}",
        ip=ip,
        data={"lock_event_id": le.id, "kind": ADMIN_KIND, "message": le.message, "via": via},
    )
    await db.commit()
    await _push(db, device, le)
    return le


async def unlock_device(
    db: AsyncSession, device_id: int, admin: AdminUser, ip: str | None = None, via: str | None = None
) -> tuple[Device, int]:
    """Open whatever keeps this laptop locked (an admin's lock or an automatic one), without waiting for a request.
    A request already waiting counts as approved: the number of those is returned too, so the admin is told."""
    device = await _device(db, device_id, admin)
    still_open = select(LockEvent).where(LockEvent.device_id == device.id, LockEvent.status.in_(OPEN_STATUSES))
    # Oldest lock first, then the laptop: the order of release_locks() (a check-out) and decide(). With another order
    # the two could each hold what the other waits for.
    oldest_first = still_open.order_by(LockEvent.id).with_for_update().execution_options(populate_existing=True)
    locks = (await db.scalars(oldest_first)).all()
    if not locks and device.state != DeviceState.LOCKED:
        raise LockError("This laptop is not locked.", 409)
    now, approved = utcnow(), 0
    for le in locks:
        le.status, le.unlocked_at = LockStatus.APPROVED, now
        waiting = select(UnlockRequest).where(UnlockRequest.lock_event_id == le.id, UnlockRequest.decision.is_(None))
        for req in (await db.scalars(waiting)).all():
            req.decision, req.decided_at, req.decided_by_admin_id = "approved", now, admin.id
            approved += 1
        await resolve_lock_alerts(db, le)
    await db.flush()
    await db.refresh(device, with_for_update=True)
    if device.revoked_at is not None:  # removed meanwhile: its state stays OFF_DUTY
        await db.rollback()
        raise LockError("This laptop was removed.", 409)
    newer = await db.scalar(
        still_open.order_by(LockEvent.id.desc()).limit(1)
    )  # locked again while we were opening it: that one stays
    emp = await db.get(Employee, device.employee_id)
    device.state = DeviceState.LOCKED if newer else await attendance_state(db, emp, now + LOOK_AHEAD)
    audit(
        db,
        f"admin:{admin.id}",
        "device_unlocked",
        f"device:{device.id}",
        ip=ip,
        data={"lock_event_ids": [le.id for le in locks], "approved_requests": approved, "via": via},
    )
    await db.commit()
    await _push(db, device, newer)
    return device, approved
