"""The 20-minute rule and admin approval of unlocks."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.runtime_config import get_runtime_config
from app.models import (
    AdminUser,
    Device,
    DeviceState,
    Employee,
    LockEvent,
    LockStatus,
    Role,
    UnlockRequest,
)
from app.services.alerts import audit, raise_alert, resolve_lock_alerts
from app.services.attendance import attendance_state, minutes_in, refresh_device_states, working_intervals
from app.services.crm_client import CrmClient
from app.services.crm_sync import refresh_employee
from app.services.realtime import hub

log = logging.getLogger(__name__)

OPEN_STATUSES = (LockStatus.LOCKED, LockStatus.PENDING, LockStatus.REJECTED)


async def _hold(db: AsyncSession, lock_event_id: int) -> LockEvent | None:
    """The lock, held until the commit: a decision, a new request, an escalation and a check-out of the same lock
    come one after the other, each seeing what the one before saved. Always taken before the request row."""
    return await db.get(LockEvent, lock_event_id, with_for_update=True, populate_existing=True)


class LockError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class LockDecision:
    action: str  # "lock" | "none"
    lock_event_id: int | None
    working_gap_min: float
    reason: str


async def evaluate_gap(
    db: AsyncSession, crm: CrmClient, device: Device, closed_at: datetime, reopened_at: datetime, kind: str = "closed"
) -> LockDecision:
    """Called by the agent after resume/boot with the closed..reopened window, or (kind "idle") when there was no
    mouse or keyboard input in that window."""
    if reopened_at <= closed_at:
        raise LockError("reopened_at must be after closed_at")
    now = utcnow()
    if reopened_at > now + timedelta(minutes=5):
        raise LockError("reopened_at is in the future")
    emp = await db.get(Employee, device.employee_id)
    assert emp is not None
    cfg = get_runtime_config().effective(emp.department, emp.crm_employee_id)

    # Idempotent: the agent may retry the same report.
    existing = await db.scalar(select(LockEvent).where(LockEvent.device_id == device.id, LockEvent.closed_at == closed_at))
    if existing is None:
        # A report overlapping a lock that is still open belongs to that lock.
        existing = await db.scalar(
            select(LockEvent).where(
                LockEvent.device_id == device.id,
                LockEvent.status.in_(OPEN_STATUSES),
                LockEvent.closed_at < reopened_at,
                LockEvent.reopened_at > closed_at,
            )
        )
    if existing is not None:
        locked = existing.status in OPEN_STATUSES
        return LockDecision("lock" if locked else "none", existing.id, float(existing.working_gap_min), "duplicate")

    raw_gap = (reopened_at - closed_at).total_seconds() / 60
    if not cfg.lock.enabled:
        return LockDecision("none", None, 0.0, "lock_disabled")
    idle = kind == "idle"
    if idle and cfg.lock.idle_lock_min <= 0:
        return LockDecision("none", None, 0.0, "lock_disabled")
    # Idle: reported at exactly the limit; a minute of slack because the laptop hears of a check-in a little late.
    limit = cfg.lock.idle_lock_min - 1 if idle else cfg.lock.threshold_min
    if raw_gap <= limit:
        return LockDecision("none", None, 0.0, "below_threshold")

    always = idle and cfg.lock.idle_lock_always  # only the idle time decides
    # Make sure breaks / punch-outs during the gap are known before deciding.
    fresh = await refresh_employee(db, crm, emp, closed_at - timedelta(hours=12), reopened_at)
    if not fresh and not always and not cfg.lock.lock_when_crm_unreachable:
        log.warning("Skipping lock for device %s: CRM unreachable", device.id)
        return LockDecision("none", None, 0.0, "crm_unreachable")

    gap = round(minutes_in(await working_intervals(db, emp, closed_at, reopened_at)), 1)
    if gap <= limit and not always:
        return LockDecision("none", None, gap, "gap_outside_working_time")

    await db.refresh(device)
    if device.revoked_at is not None:  # removed while we waited for the CRM: it could never ask to unlock
        return LockDecision("none", None, gap, "revoked")
    current = await attendance_state(db, emp, now)
    if current != DeviceState.WORKING and not always:
        # Not working right now (break / punched out): log the gap, don't lock.
        le = LockEvent(
            device_id=device.id, closed_at=closed_at, reopened_at=reopened_at, working_gap_min=gap, status=LockStatus.RECORDED
        )
        db.add(le)
        await db.commit()
        return LockDecision("none", le.id, gap, "not_working_now")

    le = LockEvent(
        device_id=device.id, closed_at=closed_at, reopened_at=reopened_at, working_gap_min=gap, status=LockStatus.LOCKED
    )
    db.add(le)
    device.state = DeviceState.LOCKED
    await db.flush()
    audit(
        db,
        "system",
        "device_locked",
        f"device:{device.id}",
        data={"gap_min": gap, "total_min": round(raw_gap, 1), "lock_event_id": le.id, "kind": kind},
    )
    await db.commit()
    await hub.send(
        device.id, {"type": "state.changed", "state": DeviceState.LOCKED, "lock_event_id": le.id, "at": now.isoformat()}
    )
    return LockDecision("lock", le.id, gap, "locked")


async def request_unlock(
    db: AsyncSession, device: Device, lock_event_id: int, reason_code: str, reason_text: str | None
) -> UnlockRequest:
    le = await _hold(db, lock_event_id)
    if le is None or le.device_id != device.id:
        raise LockError("lock event not found", 404)
    if le.status not in OPEN_STATUSES:
        raise LockError(f"lock is already {le.status}", 409)
    emp = await db.get(Employee, device.employee_id)
    assert emp is not None
    cfg = get_runtime_config().effective(emp.department, emp.crm_employee_id)
    if reason_code not in cfg.lock.reasons:
        raise LockError(f"reason_code must be one of {cfg.lock.reasons}", 422)
    pending = await db.scalar(select(UnlockRequest).where(UnlockRequest.lock_event_id == le.id, UnlockRequest.decision.is_(None)))
    if pending is not None:
        pending.reason_code, pending.reason_text = reason_code, reason_text
        req = pending
    else:
        req = UnlockRequest(lock_event_id=le.id, reason_code=reason_code, reason_text=reason_text, approver_id=emp.manager_id)
        db.add(req)
    le.status = LockStatus.PENDING
    await db.flush()
    await resolve_lock_alerts(db, le, ("lock.rejected",))  # asked again: the earlier "no" is settled
    await raise_alert(
        db,
        "lock.requested",
        employee_id=emp.id,
        device_id=device.id,
        data={
            "lock_event_id": le.id,
            "unlock_request_id": req.id,
            "gap_min": float(le.working_gap_min),  # working time only: 0 for an idle lock on a break
            "total_min": round((le.reopened_at - le.closed_at).total_seconds() / 60, 1),
            "reason": reason_code,
        },
        dedupe=False,
    )
    await db.commit()
    return req


async def can_decide(db: AsyncSession, admin: AdminUser | None, crm_actor: Employee | None, employee: Employee) -> bool:
    if admin is not None:
        if admin.role in (Role.OWNER, Role.HR, Role.IT):
            return True
        return (
            admin.role == Role.MANAGER
            and admin.employee_id is not None
            and admin.employee_id
            in (
                employee.manager_id,
                employee.backup_approver_id,
            )
        )
    if crm_actor is not None:
        if crm_actor.id in (employee.manager_id, employee.backup_approver_id):
            return True
        linked = await db.scalar(select(AdminUser).where(AdminUser.employee_id == crm_actor.id, AdminUser.active.is_(True)))
        return linked is not None and linked.role in (Role.OWNER, Role.HR, Role.IT)
    return False


async def decide(
    db: AsyncSession,
    request_id: int,
    approve: bool,
    *,
    admin: AdminUser | None = None,
    crm_actor: Employee | None = None,
    comment: str | None = None,
    ip: str | None = None,
) -> UnlockRequest:
    req = await db.get(UnlockRequest, request_id)
    if req is None:
        raise LockError("unlock request not found", 404)
    le = await _hold(db, req.lock_event_id)
    assert le is not None
    await db.refresh(req)
    if req.decision is not None:
        raise LockError(f"already {req.decision}", 409)
    if le.status not in OPEN_STATUSES:  # e.g. checked out: a "reject" must not lock it again
        raise LockError(f"lock is already {le.status}", 409)
    device = await db.get(Device, le.device_id)
    assert device is not None
    emp = await db.get(Employee, device.employee_id)
    assert emp is not None
    if not await can_decide(db, admin, crm_actor, emp):
        raise LockError("not allowed to decide for this employee", 403)

    now = utcnow()
    req.decision = "approved" if approve else "rejected"
    req.decided_at, req.comment = now, comment
    req.decided_by_admin_id = admin.id if admin else None
    req.decided_by_employee_id = crm_actor.id if crm_actor else None
    actor = f"admin:{admin.id}" if admin else f"crm:{crm_actor.crm_employee_id if crm_actor else '?'}"
    audit(db, actor, "unlock_" + req.decision, f"lock_event:{le.id}", ip=ip, data={"request_id": req.id, "comment": comment})
    await resolve_lock_alerts(db, le)

    if approve:
        le.status, le.unlocked_at = LockStatus.APPROVED, now
        other = await db.scalar(
            select(LockEvent)
            .where(LockEvent.device_id == device.id, LockEvent.id != le.id, LockEvent.status.in_(OPEN_STATUSES))
            .order_by(LockEvent.id.desc())
            .limit(1)
        )
        if other is not None:
            # Another lock on this laptop is still open: it stays locked until that one is decided too.
            device.state = DeviceState.LOCKED
            await db.commit()
            await hub.send(device.id, {"type": "unlock.approved", "lock_event_id": le.id, "comment": comment})
            await hub.send(
                device.id,
                {"type": "state.changed", "state": DeviceState.LOCKED, "lock_event_id": other.id, "at": now.isoformat()},
            )
            return req
        device.state = DeviceState.OFF_DUTY  # recomputed just below
        await db.commit()
        await hub.send(device.id, {"type": "unlock.approved", "lock_event_id": le.id, "comment": comment})
        await refresh_device_states(db, [emp.id])
    else:
        le.status = LockStatus.REJECTED
        await raise_alert(
            db, "lock.rejected", employee_id=emp.id, device_id=device.id, data={"lock_event_id": le.id}, dedupe=False
        )
        await db.commit()
        await hub.send(device.id, {"type": "unlock.rejected", "lock_event_id": le.id, "comment": comment})
    return req


async def escalate_pending(db: AsyncSession) -> int:
    """Hand pending requests to the backup approver after `escalate_after_min`."""
    now = utcnow()
    count = 0
    rows = (
        await db.scalars(select(UnlockRequest).where(UnlockRequest.decision.is_(None), UnlockRequest.escalated_at.is_(None)))
    ).all()
    for req in rows:
        le = await db.get(LockEvent, req.lock_event_id)
        device = await db.get(Device, le.device_id) if le else None
        emp = await db.get(Employee, device.employee_id) if device else None
        if emp is None:
            continue
        cfg = get_runtime_config().effective(emp.department, emp.crm_employee_id)
        if now - req.requested_at < timedelta(minutes=cfg.lock.escalate_after_min):
            continue
        le = await _hold(db, req.lock_event_id)
        await db.refresh(req)
        if le.status not in OPEN_STATUSES or req.decision is not None:  # settled meanwhile
            await db.commit()
            continue
        req.escalated_at = now
        if emp.backup_approver_id:
            req.approver_id = emp.backup_approver_id
        await raise_alert(
            db,
            "lock.escalated",
            employee_id=emp.id,
            device_id=device.id,
            data={"unlock_request_id": req.id, "approver_id": req.approver_id},
            dedupe=False,
        )
        count += 1
        await db.commit()  # one at a time: never holds two people's locks
    await db.commit()
    return count
