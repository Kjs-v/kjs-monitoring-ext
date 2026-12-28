"""The 20-minute rule and admin approval of unlocks."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.runtime_config import get_runtime_config
from app.models import (
    ActivityEvent,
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
from app.services.attendance import (
    Interval,
    attendance_state,
    minutes_in,
    refresh_device_states,
    subtract,
    working_intervals,
)
from app.services.crm_client import CrmClient
from app.services.crm_sync import refresh_employee
from app.services.realtime import hub

log = logging.getLogger(__name__)

OPEN_STATUSES = (LockStatus.LOCKED, LockStatus.PENDING, LockStatus.REJECTED)
ADMIN_KIND = "admin"  # LockEvent.kind of a lock made by hand (admin_lock.py)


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


async def _open_admin_lock(db: AsyncSession, device: Device) -> LockEvent | None:
    q = select(LockEvent).where(
        LockEvent.device_id == device.id, LockEvent.kind == ADMIN_KIND, LockEvent.status.in_(OPEN_STATUSES)
    )
    return await db.scalar(q.order_by(LockEvent.id.desc()).limit(1))


async def _no_new_lock(db: AsyncSession, device: Device, gap: float, reason: str) -> LockDecision:
    """This report locks nothing. Locked by an admin, the laptop stays on that lock."""
    by_admin = await _open_admin_lock(db, device)
    if by_admin is not None:
        return LockDecision("lock", by_admin.id, gap, "locked_by_admin")
    return LockDecision("none", None, gap, reason)


async def _known_report(db: AsyncSession, device: Device, closed_at: datetime, reopened_at: datetime) -> LockDecision | None:
    """The answer to a report we have already (the agent may retry), or one overlapping an automatic lock that is
    still open: it belongs to that lock. None = a new one."""
    existing = await db.scalar(select(LockEvent).where(LockEvent.device_id == device.id, LockEvent.closed_at == closed_at))
    if existing is None:
        existing = await db.scalar(
            select(LockEvent).where(
                LockEvent.device_id == device.id,
                LockEvent.status.in_(OPEN_STATUSES),
                or_(LockEvent.kind.is_(None), LockEvent.kind != ADMIN_KIND),
                LockEvent.closed_at < reopened_at,
                LockEvent.reopened_at > closed_at,
            )
        )
    if existing is None:
        return None
    gap = float(existing.working_gap_min)
    if existing.status in OPEN_STATUSES:
        return LockDecision("lock", existing.id, gap, "duplicate")
    by_admin = await _open_admin_lock(db, device)
    if by_admin is not None:
        return LockDecision("lock", by_admin.id, gap, "duplicate")
    return LockDecision("none", existing.id, gap, "duplicate")


async def _outside_admin_locks(db: AsyncSession, device: Device, start: datetime, end: datetime) -> list[Interval]:
    """start..end without the time an admin kept this laptop locked: nobody could work on it then, so that time is
    never the employee's to explain and never locks it again after the admin's unlock."""
    rows = await db.execute(
        select(LockEvent.closed_at, LockEvent.unlocked_at).where(
            LockEvent.device_id == device.id,
            LockEvent.kind == ADMIN_KIND,
            LockEvent.closed_at < end,
            or_(LockEvent.unlocked_at.is_(None), LockEvent.unlocked_at > start),
        )
    )
    return subtract(Interval(start, end), [Interval(s, u or end) for s, u in rows])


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

    known = await _known_report(db, device, closed_at, reopened_at)
    if known is not None:
        return known
    if not cfg.lock.enabled:
        return await _no_new_lock(db, device, 0.0, "lock_disabled")
    idle = kind == "idle"
    if idle and cfg.lock.idle_lock_min <= 0:
        return await _no_new_lock(db, device, 0.0, "lock_disabled")
    # Idle: reported at exactly the limit; a minute of slack because the laptop hears of a check-in a little late.
    limit = cfg.lock.idle_lock_min - 1 if idle else cfg.lock.threshold_min
    if minutes_in(await _outside_admin_locks(db, device, closed_at, reopened_at)) <= limit:
        return await _no_new_lock(db, device, 0.0, "below_threshold")

    always = idle and cfg.lock.idle_lock_always  # only the idle time decides
    # Make sure breaks / punch-outs during the gap are known before deciding. This ends our transaction before the
    # call to the CRM (no connection held while it answers), so everything below reads the database afresh.
    fresh = await refresh_employee(db, crm, emp, closed_at - timedelta(hours=12), reopened_at)
    if not fresh and not always and not cfg.lock.lock_when_crm_unreachable:
        log.warning("Skipping lock for device %s: CRM unreachable", device.id)
        return await _no_new_lock(db, device, 0.0, "crm_unreachable")

    # Held until the commit, and looked at again: an admin may have locked or unlocked it while the CRM answered.
    await db.refresh(device, with_for_update=True)
    if device.revoked_at is not None:  # removed while we waited for the CRM: it could never ask to unlock
        return LockDecision("none", None, 0.0, "revoked")
    known = await _known_report(db, device, closed_at, reopened_at)
    if known is not None:
        return known
    parts = await _outside_admin_locks(db, device, closed_at, reopened_at)
    raw_gap = minutes_in(parts)
    if raw_gap <= limit:
        return await _no_new_lock(db, device, 0.0, "below_threshold")
    gap = round(sum([minutes_in(await working_intervals(db, emp, p.start, p.end)) for p in parts]), 1)
    if gap <= limit and not always:
        return await _no_new_lock(db, device, gap, "gap_outside_working_time")
    reopened_at = parts[-1].end

    by_admin = await _open_admin_lock(db, device)
    if by_admin is not None:
        # No second lock beside the admin's (it would hide the admin's text and outlive the unlock), but the time
        # the laptop was shut before it still belongs in the reports.
        db.add(
            LockEvent(
                device_id=device.id,
                closed_at=closed_at,
                reopened_at=reopened_at,
                working_gap_min=gap,
                status=LockStatus.RECORDED,
                kind=kind,
            )
        )
        await db.commit()
        return LockDecision("lock", by_admin.id, gap, "locked_by_admin")

    current = await attendance_state(db, emp, now)
    if current != DeviceState.WORKING and (not always or current == DeviceState.MEETING):
        # Not working right now (break / punched out): log the gap, don't lock. In a meeting never, even with
        # idle_lock_always: the laptop may be shut or left on the desk.
        le = LockEvent(
            device_id=device.id,
            closed_at=closed_at,
            reopened_at=reopened_at,
            working_gap_min=gap,
            status=LockStatus.RECORDED,
            kind=kind,
        )
        db.add(le)
        await db.commit()
        return LockDecision("none", le.id, gap, "not_working_now")

    le = LockEvent(
        device_id=device.id,
        closed_at=closed_at,
        reopened_at=reopened_at,
        working_gap_min=gap,
        status=LockStatus.LOCKED,
        kind=kind,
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
        # Locked by an admin: no manager may open it, so it waits for the admins and not in the manager's list
        approver = None if le.kind == ADMIN_KIND else emp.manager_id
        req = UnlockRequest(lock_event_id=le.id, reason_code=reason_code, reason_text=reason_text, approver_id=approver)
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
            "kind": le.kind,  # admin: the CRM rings the admins only
            "gap_min": float(le.working_gap_min),  # working time only: 0 for an idle lock on a break
            "total_min": round((le.reopened_at - le.closed_at).total_seconds() / 60, 1),
            "reason": reason_code,
        },
        dedupe=False,
    )
    await db.commit()
    return req


async def can_decide(db: AsyncSession, admin: AdminUser | None, crm_actor: Employee | None, employee: Employee) -> bool:
    # Nobody approves their own unlock: not an owner / HR / IT account linked to them, not themselves as their own
    # backup approver in the CRM.
    if admin is not None:
        if admin.employee_id is not None and admin.employee_id == employee.id:
            return False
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
        if crm_actor.id == employee.id:
            return False
        if crm_actor.id in (employee.manager_id, employee.backup_approver_id):
            return True
        return await _full_access(db, None, crm_actor)
    return False


async def _full_access(db: AsyncSession, admin: AdminUser | None, crm_actor: Employee | None) -> bool:
    if admin is None and crm_actor is not None:
        admin = await db.scalar(select(AdminUser).where(AdminUser.employee_id == crm_actor.id, AdminUser.active.is_(True)))
    return admin is not None and admin.role in (Role.OWNER, Role.HR, Role.IT)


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
    if le.kind == ADMIN_KIND and not await _full_access(db, admin, crm_actor):
        raise LockError("an admin locked this laptop: only an admin can decide", 403)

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
                {
                    "type": "state.changed",
                    "state": DeviceState.LOCKED,
                    "lock_event_id": other.id,
                    "lock_message": lock_text(other, get_runtime_config().effective(emp.department, emp.crm_employee_id)),
                    "at": now.isoformat(),
                },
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
        if emp.backup_approver_id and le.kind != ADMIN_KIND:  # an admin's lock: the alert reminds the admins
            req.approver_id = emp.backup_approver_id
        await raise_alert(
            db,
            "lock.escalated",
            employee_id=emp.id,
            device_id=device.id,
            data={"unlock_request_id": req.id, "approver_id": req.approver_id, "kind": le.kind},
            dedupe=False,
        )
        count += 1
        await db.commit()  # one at a time: never holds two people's locks
    await db.commit()
    return count


async def _idle_seconds(db: AsyncSession, device_ids: list[int], start: datetime, upto: datetime) -> float:
    """Idle time (no mouse or keyboard) stored between start and upto. Only working time is ever stored, so breaks and
    time off duty never count."""
    rows = await db.execute(
        select(ActivityEvent.started_at, ActivityEvent.ended_at).where(
            ActivityEvent.device_id.in_(device_ids),
            ActivityEvent.source == "app",
            ActivityEvent.is_idle.is_(True),
            ActivityEvent.started_at < upto,
            ActivityEvent.ended_at > start,
        )
    )
    return sum(max(0.0, (min(t, upto) - max(s, start)).total_seconds()) for s, t in rows)


async def check_daily_idle(db: AsyncSession, device: Device) -> LockDecision:
    """The daily idle rule, after each activity upload: idle time added up over the day past lock.idle_daily_limit_min
    locks the laptop. Someone unlocked while already over the limit is locked again after lock.idle_daily_step_min more
    idle minutes counted from that unlock (whichever lock it was: a 15-minute idle lock at the same moment counts too,
    so nobody is locked twice for the same minutes)."""
    emp = await db.get(Employee, device.employee_id)
    assert emp is not None
    cfg = get_runtime_config().effective(emp.department, emp.crm_employee_id)
    limit, step = cfg.lock.idle_daily_limit_min, cfg.lock.idle_daily_step_min
    if not cfg.lock.enabled or limit <= 0:
        return LockDecision("none", None, 0.0, "lock_disabled")
    now = utcnow()
    local = now.astimezone(cfg.tz)
    start = datetime.combine(local.date(), datetime.min.time(), tzinfo=cfg.tz).astimezone(now.tzinfo)
    # One upload after the other for this laptop: two at once must not both lock.
    await db.execute(select(Device.id).where(Device.id == device.id).with_for_update())
    await db.refresh(device)
    if device.revoked_at is not None:
        return LockDecision("none", None, 0.0, "revoked")
    ids = list((await db.scalars(select(Device.id).where(Device.employee_id == emp.id))).all())
    total = await _idle_seconds(db, ids, start, now) / 60
    if total < limit:
        return LockDecision("none", None, round(total, 1), "below_threshold")
    if await db.scalar(
        select(LockEvent.id).where(LockEvent.device_id == device.id, LockEvent.status.in_(OPEN_STATUSES)).limit(1)
    ):
        return LockDecision("none", None, round(total, 1), "already_locked")
    last = await db.scalar(
        select(LockEvent)
        .where(LockEvent.device_id.in_(ids), LockEvent.unlocked_at.is_not(None), LockEvent.unlocked_at >= start)
        .order_by(LockEvent.unlocked_at.desc())
        .limit(1)
    )
    if last is not None:
        at_unlock = await _idle_seconds(db, ids, start, last.unlocked_at) / 60
        if at_unlock >= limit and total - at_unlock < step:
            return LockDecision("none", None, round(total, 1), "below_step")
    if await attendance_state(db, emp, now) != DeviceState.WORKING:
        return LockDecision("none", None, round(total, 1), "not_working_now")

    gap = round(total, 1)
    le = LockEvent(
        device_id=device.id,
        closed_at=now,
        reopened_at=now,
        working_gap_min=gap,
        status=LockStatus.LOCKED,
        kind="idle_daily",
    )
    db.add(le)
    device.state = DeviceState.LOCKED
    await db.flush()
    audit(
        db,
        "system",
        "device_locked",
        f"device:{device.id}",
        data={"idle_today_min": gap, "limit_min": limit, "lock_event_id": le.id, "kind": "idle_daily"},
    )
    await db.commit()
    try:  # lost (Redis down)? The lock is saved: the laptop sees it at its next /state.
        await hub.send(
            device.id,
            {
                "type": "state.changed",
                "state": DeviceState.LOCKED,
                "lock_event_id": le.id,
                "lock_message": daily_idle_message(cfg),
                "at": now.isoformat(),
            },
        )
    except Exception:
        log.exception("daily idle lock not pushed to device %s", device.id)
    return LockDecision("lock", le.id, gap, "locked")


def lock_text(lock: LockEvent | None, cfg) -> str | None:
    """The lock screen's text when the server (not the laptop) started the lock. None = the laptop's own text."""
    if lock is not None and lock.kind == "idle_daily":
        return daily_idle_message(cfg)
    if lock is not None and lock.kind == ADMIN_KIND:
        return lock.message or cfg.lock.admin_message
    return None


def daily_idle_message(cfg) -> str:
    return cfg.lock.idle_daily_message.format(limit=cfg.lock.idle_daily_limit_min)
