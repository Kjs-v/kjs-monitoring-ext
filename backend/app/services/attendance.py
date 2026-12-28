"""Working-time intervals and device state, derived from CRM attendance."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.db import utcnow
from app.core.runtime_config import get_runtime_config
from app.models import Device, DeviceState, Employee, LockEvent, LockStatus, UnlockRequest, WorkSession
from app.services.alerts import audit, resolve_lock_alerts
from app.services.realtime import hub


@dataclass(frozen=True)
class Interval:
    start: datetime
    end: datetime

    def overlaps(self, start: datetime, end: datetime) -> bool:
        return self.start < end and start < self.end

    def contains(self, at: datetime) -> bool:
        return self.start <= at < self.end


def subtract(base: Interval, cuts: Iterable[Interval]) -> list[Interval]:
    parts = [base]
    for cut in sorted(cuts, key=lambda c: c.start):
        nxt: list[Interval] = []
        for p in parts:
            if not p.overlaps(cut.start, cut.end):
                nxt.append(p)
                continue
            if p.start < cut.start:
                nxt.append(Interval(p.start, cut.start))
            if cut.end < p.end:
                nxt.append(Interval(cut.end, p.end))
        parts = nxt
    return parts


def clip(intervals: Sequence[Interval], start: datetime, end: datetime) -> list[Interval]:
    out = []
    for iv in intervals:
        s, e = max(iv.start, start), min(iv.end, end)
        if e > s:
            out.append(Interval(s, e))
    return out


def minutes_in(intervals: Sequence[Interval]) -> float:
    return sum((iv.end - iv.start).total_seconds() for iv in intervals) / 60


async def _sessions(db: AsyncSession, employee_id: int, start: datetime, end: datetime) -> list[WorkSession]:
    q = (
        select(WorkSession)
        .where(
            WorkSession.employee_id == employee_id,
            WorkSession.punch_in_at < end,
            or_(WorkSession.punch_out_at.is_(None), WorkSession.punch_out_at > start),
        )
        .options(selectinload(WorkSession.breaks))
        .order_by(WorkSession.punch_in_at)
    )
    return list((await db.scalars(q)).all())


async def working_intervals(db: AsyncSession, employee: Employee, start: datetime, end: datetime) -> list[Interval]:
    """Times inside [start, end) when the employee was punched in and not on a pausing break."""
    cfg = get_runtime_config().effective(employee.department, employee.crm_employee_id)
    result: list[Interval] = []
    for ws in await _sessions(db, employee.id, start, end):
        session_iv = Interval(ws.punch_in_at, ws.punch_out_at or end)
        cuts = [Interval(b.start_at, b.end_at or end) for b in ws.breaks if cfg.attendance.pauses(b.type)]
        result.extend(subtract(session_iv, cuts))
    return clip(sorted(result, key=lambda i: i.start), start, end)


async def meeting_intervals(db: AsyncSession, employee: Employee, start: datetime, end: datetime) -> list[Interval]:
    """Times inside [start, end) when the employee was punched in and in a meeting (a break of a meeting type)."""
    cfg = get_runtime_config().effective(employee.department, employee.crm_employee_id)
    result: list[Interval] = []
    for ws in await _sessions(db, employee.id, start, end):
        session_end = ws.punch_out_at or end
        for b in ws.breaks:
            if cfg.attendance.is_meeting(b.type):
                s, e = max(b.start_at, ws.punch_in_at), min(b.end_at or end, session_end)
                if e > s:
                    result.append(Interval(s, e))
    return clip(sorted(result, key=lambda i: i.start), start, end)


async def attendance_state(db: AsyncSession, employee: Employee, at: datetime | None = None) -> DeviceState:
    at = at or utcnow()
    cfg = get_runtime_config().effective(employee.department, employee.crm_employee_id)
    q = (
        select(WorkSession)
        .where(
            WorkSession.employee_id == employee.id,
            WorkSession.punch_in_at <= at,
            or_(WorkSession.punch_out_at.is_(None), WorkSession.punch_out_at > at),
        )
        .options(selectinload(WorkSession.breaks))
        .order_by(WorkSession.punch_in_at.desc())
        .limit(1)
    )
    ws = await db.scalar(q)
    if ws is None:
        return DeviceState.OFF_DUTY
    for b in ws.breaks:
        if b.start_at <= at and (b.end_at is None or b.end_at > at) and cfg.attendance.pauses(b.type):
            return DeviceState.MEETING if cfg.attendance.is_meeting(b.type) else DeviceState.BREAK
    return DeviceState.WORKING


async def state_message(device: Device) -> dict:
    return {"type": "state.changed", "state": device.state, "at": utcnow().isoformat()}


async def release_locks(db: AsyncSession, dev: Device, now: datetime) -> None:
    """Close this laptop's open locks without a decision (checked out, or the laptop was removed): off the waiting
    list, no escalation, alerts cleared, and a late "reject" can't lock it again. The caller commits."""
    open_locks = (
        await db.scalars(
            select(LockEvent)
            .where(
                LockEvent.device_id == dev.id,
                LockEvent.status.in_([LockStatus.LOCKED, LockStatus.PENDING, LockStatus.REJECTED]),
            )
            .order_by(LockEvent.id)
            .with_for_update()  # a decision saved at the same moment comes first or after
            .execution_options(populate_existing=True)
        )
    ).all()
    for le in open_locks:
        le.status = LockStatus.RELEASED
        le.unlocked_at = now
        waiting = select(UnlockRequest).where(UnlockRequest.lock_event_id == le.id, UnlockRequest.decision.is_(None))
        for req in (await db.scalars(waiting)).all():
            req.decision, req.decided_at = "released", now
            audit(db, "system", "unlock_released", f"lock_event:{le.id}", data={"request_id": req.id})
        await resolve_lock_alerts(db, le)


# The CRM keeps each person's events in order by moving a quick second punch 1-2 s later than it really was, so
# an event may be a moment in the future when it arrives. States look this far ahead, or they would be worked
# out from before that event (checked out, but still tracked).
LOOK_AHEAD = timedelta(seconds=5)


async def _has_open_lock(db: AsyncSession, dev: Device, *only) -> bool:
    q = select(LockEvent.id).where(
        LockEvent.device_id == dev.id,
        LockEvent.status.in_([LockStatus.LOCKED, LockStatus.PENDING, LockStatus.REJECTED]),
        *only,
    )
    return await db.scalar(q.limit(1)) is not None


async def refresh_device_states(db: AsyncSession, employee_ids: Iterable[int]) -> list[Device]:
    """Recompute device state from attendance, apply lock rules, push changes. Commits."""
    ids = set(employee_ids)
    if not ids:
        return []
    now = utcnow()
    # Always in the same order: two refreshes at once then never wait for each other's laptops.
    q = select(Employee).where(Employee.id.in_(ids)).order_by(Employee.id).options(selectinload(Employee.devices))
    employees = (await db.scalars(q)).all()
    changed: list[Device] = []
    for emp in employees:
        cfg = get_runtime_config().effective(emp.department, emp.crm_employee_id)
        desired = await attendance_state(db, emp, now + LOOK_AHEAD)
        for dev in sorted(emp.devices, key=lambda d: d.id):
            if dev.revoked_at is not None:
                continue
            if dev.state == DeviceState.LOCKED:
                if await _has_open_lock(db, dev, LockEvent.kind == "admin"):
                    continue  # only an admin opens it, whatever release_on_punch_out says
                # with idle_lock_always a laptop also locks off duty: the next refresh must not open it again
                if desired != DeviceState.OFF_DUTY or not cfg.lock.release_on_punch_out or cfg.lock.idle_lock_always:
                    continue  # a break never unlocks a laptop
                await release_locks(db, dev, now)
            elif dev.state == desired:
                continue
            # Read again with its row held (after its locks: the order everywhere). It may have been locked or removed
            # since we read it, and writing our state over that would open it with the lock still on.
            await db.flush()
            await db.refresh(dev, with_for_update=True)
            if dev.revoked_at is not None or await _has_open_lock(db, dev):
                continue
            if dev.state != desired:
                dev.state = desired
                changed.append(dev)
    await db.commit()
    for dev in changed:
        await hub.send(dev.id, await state_message(dev))
    return changed
