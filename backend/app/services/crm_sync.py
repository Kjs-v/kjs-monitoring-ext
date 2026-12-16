"""Polling the CRM and applying attendance changes."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import upsert_insert, utcnow
from app.core.settings import get_settings
from app.models import (
    ActivityEvent,
    Break,
    CrmEvent,
    CrmSyncState,
    Device,
    Employee,
    OpenItem,
    Screenshot,
    WorkSession,
)
from app.services import crm_push  # noqa: F401  (registers the push-to-CRM listeners)
from app.services.alerts import raise_alert, resolve_alerts
from app.services.attendance import refresh_device_states, working_intervals
from app.services.crm_client import AttendanceChange, CrmClient, CrmEmployee, CrmError
from app.services.devices import notify_revoked, revoke_device

log = logging.getLogger(__name__)

ALERT_AFTER_FAILURES = 3
# Only this status revokes a person's laptops (for good). A CRM "disabled" account (a suspension) can be
# switched back on, so it must never revoke: a disabled person can't punch in, so nothing is tracked anyway.
REVOKING_STATUS = "exited"


async def _open_session(db: AsyncSession, employee_id: int, at: datetime) -> WorkSession | None:
    return await db.scalar(
        select(WorkSession)
        .where(WorkSession.employee_id == employee_id, WorkSession.punch_out_at.is_(None), WorkSession.punch_in_at <= at)
        .order_by(WorkSession.punch_in_at.desc())
        .limit(1)
    )


async def _open_break(db: AsyncSession, session_id: int) -> Break | None:
    return await db.scalar(
        select(Break).where(Break.work_session_id == session_id, Break.end_at.is_(None)).order_by(Break.start_at.desc()).limit(1)
    )


async def apply_changes(db: AsyncSession, changes: Iterable[AttendanceChange]) -> dict[int, datetime]:
    """Apply CRM changes idempotently. Returns {employee_id: earliest change time}."""
    affected: dict[int, datetime] = {}
    for ch in sorted(changes, key=lambda c: c.at):
        emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == ch.employee_id))
        # Atomic "store once": the push, the scheduled poll and an on-demand poll (lock check, sync-now) may
        # see the same event at the same time; only the one whose insert succeeds applies it.
        # Unknown person (approved in the CRM after our last employee sync, and that sync failed): stored with
        # applied_at NULL and applied once they are known (apply_pending_events), so the cursor can move on.
        stored = await db.execute(
            upsert_insert(db)(CrmEvent)
            .values(
                crm_event_id=ch.id,
                crm_employee_id=ch.employee_id,
                event=ch.event,
                at=ch.at,
                break_type=ch.break_type,
                applied_at=utcnow() if emp is not None else None,
            )  # fmt: skip
            .on_conflict_do_nothing(index_elements=["crm_event_id"])
        )
        if emp is None:
            log.warning("CRM event %s for unknown employee %s (kept until they are known)", ch.id, ch.employee_id)
            continue
        if stored.rowcount != 1 and not await _claim(db, ch.id):  # seen before: applied, or waiting for this person
            continue
        await _apply_one(db, emp, ch)
        affected[emp.id] = min(affected.get(emp.id, ch.at), ch.at)
    return affected


async def _claim(db: AsyncSession, crm_event_id: str) -> bool:
    """Take a stored, not yet applied event: only one caller gets it."""
    claimed = await db.execute(
        update(CrmEvent)
        .where(CrmEvent.crm_event_id == crm_event_id, CrmEvent.applied_at.is_(None))
        .values(applied_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    return claimed.rowcount == 1


async def apply_pending_events(db: AsyncSession, crm_ids: Iterable[str]) -> dict[int, datetime]:
    """Events that came before we knew the person, applied in order now that we do."""
    ids = set(crm_ids)
    if not ids:
        return {}
    pending = (
        await db.scalars(
            select(CrmEvent)
            .where(CrmEvent.applied_at.is_(None), CrmEvent.crm_employee_id.in_(ids))
            .order_by(CrmEvent.at, CrmEvent.id)
        )
    ).all()
    changes = [AttendanceChange(e.crm_event_id, e.crm_employee_id, e.event, e.at, e.break_type) for e in pending]
    return await apply_changes(db, changes) if changes else {}


async def _apply_one(db: AsyncSession, emp: Employee, ch: AttendanceChange) -> None:
    session = await _open_session(db, emp.id, ch.at)
    if ch.event == "punch_in":
        if session is None:
            db.add(WorkSession(employee_id=emp.id, punch_in_at=ch.at))
    elif ch.event == "punch_out":
        if session is not None:
            br = await _open_break(db, session.id)
            if br is not None:
                br.end_at = ch.at
            session.punch_out_at = ch.at
    elif ch.event == "break_start":
        if session is not None and await _open_break(db, session.id) is None:
            db.add(Break(work_session_id=session.id, type=ch.break_type, start_at=ch.at))
    elif ch.event == "break_end":
        if session is not None:
            br = await _open_break(db, session.id)
            if br is not None:
                br.end_at = ch.at
    # "leave": nothing to store; no punch-in means OFF_DUTY.
    await db.flush()


async def purge_outside_working(db: AsyncSession, employee: Employee, start: datetime, end: datetime) -> int:
    """Delete activity and screenshots captured in [start, end) outside working time
    (e.g. between the real break start and the moment the poll noticed it)."""
    # locked: an upload of open items at this moment (ingest_open_items) comes first or after
    locked = select(Device.id).where(Device.employee_id == employee.id).order_by(Device.id).with_for_update(key_share=True)
    device_ids = list((await db.scalars(locked)).all())
    intervals = await working_intervals(db, employee, start, end)
    if not device_ids:
        return 0
    removed = 0
    events = (
        await db.scalars(
            select(ActivityEvent).where(
                ActivityEvent.device_id.in_(device_ids), ActivityEvent.ended_at > start, ActivityEvent.started_at < end
            )
        )
    ).all()
    for ev in events:
        inside = [iv for iv in intervals if iv.overlaps(ev.started_at, ev.ended_at)]
        if not inside:
            await db.delete(ev)
            removed += 1
            continue
        # Trim to the first working interval it overlaps (spans are short, ~2 min).
        iv = inside[0]
        ev.started_at, ev.ended_at = max(ev.started_at, iv.start), min(ev.ended_at, iv.end)
    opened = (
        await db.scalars(
            select(OpenItem).where(OpenItem.device_id.in_(device_ids), OpenItem.ended_at > start, OpenItem.started_at < end)
        )
    ).all()
    if opened:
        # Open all day, so an item reaches back before `start` and may span several intervals: one row each. What is
        # closed is never sent again, so the part after a break must be kept here.
        spans = await working_intervals(db, employee, min(i.started_at for i in opened), max(i.ended_at for i in opened))
        taken = {(i.device_id, i.key, i.started_at) for i in opened}
    for it in opened:
        first, last, sound = it.started_at, it.ended_at, it.sound_sec
        parts = [(max(first, iv.start), min(last, iv.end)) for iv in spans if iv.overlaps(first, last)]
        row: OpenItem | None = it
        for begin, stop in parts:
            if begin != first and (it.device_id, it.key, begin) in taken:
                continue
            taken.add((it.device_id, it.key, begin))
            if row is None:
                row = OpenItem(
                    device_id=it.device_id, key=it.key, kind=it.kind, app_name=it.app_name, title=it.title,
                    domain=it.domain, url=it.url, system=it.system,
                )  # fmt: skip
                db.add(row)
            row.started_at, row.ended_at = begin, stop
            row.sound_sec = int(sound * ((stop - begin) / (last - first)))
            row = None
        if row is it:
            await db.delete(it)
            removed += 1
    shots = (
        await db.scalars(
            select(Screenshot).where(
                Screenshot.device_id.in_(device_ids), Screenshot.taken_at >= start, Screenshot.taken_at < end
            )
        )
    ).all()
    for shot in shots:
        if not any(iv.contains(shot.taken_at) for iv in intervals):
            delete_screenshot_files(shot)
            await db.delete(shot)
            removed += 1
    return removed


def delete_screenshot_files(shot: Screenshot) -> None:
    base = get_settings().screenshot_dir
    for rel in (shot.storage_path, shot.thumb_path):
        try:
            (Path(base) / rel).unlink(missing_ok=True)
        except OSError:
            log.warning("Could not delete %s", rel)


async def _after_apply(db: AsyncSession, affected: dict[int, datetime]) -> None:
    now = utcnow()
    for emp_id, since in sorted(affected.items()):  # one order for all: two at once never wait for each other
        emp = await db.get(Employee, emp_id)
        if emp is not None and since < now:
            await purge_outside_working(db, emp, since, now)
    await db.commit()
    await refresh_device_states(db, affected.keys())


async def _sync_state(db: AsyncSession, key: str) -> CrmSyncState:
    st = await db.get(CrmSyncState, key)
    if st is None:
        st = CrmSyncState(key=key, consecutive_failures=0)
        db.add(st)
        await db.flush()
    return st


async def unknown_employees(db: AsyncSession, changes: Iterable[AttendanceChange]) -> set[str]:
    ids = {ch.employee_id for ch in changes}
    if not ids:
        return set()
    known = set((await db.scalars(select(Employee.crm_employee_id).where(Employee.crm_employee_id.in_(ids)))).all())
    return ids - known


async def apply_pushed(db: AsyncSession, client: CrmClient, changes: list[AttendanceChange]) -> int:
    """The CRM sends its events the moment they are saved (POST /api/crm/attendance/push). Same rules as the
    poll (each id once), so a push and a poll of the same event never apply it twice. Returns events applied."""
    if await unknown_employees(db, changes):
        await sync_employees(db, client)  # someone new: learn them first, or their first check-in is lost
    affected = await apply_changes(db, changes)
    await _after_apply(db, affected)
    return len(affected)


async def poll_attendance(db: AsyncSession, client: CrmClient) -> bool:
    st = await _sync_state(db, "attendance")
    try:
        batch = await client.attendance_changes(st.cursor)
    except CrmError as e:
        st.consecutive_failures = (st.consecutive_failures or 0) + 1
        st.last_error = str(e)[:2000]
        if st.consecutive_failures >= ALERT_AFTER_FAILURES:
            await raise_alert(db, "crm.sync_failed", data={"error": st.last_error, "failures": st.consecutive_failures})
        await db.commit()
        log.warning("CRM poll failed (%s): %s", st.consecutive_failures, e)
        return False
    if await unknown_employees(db, batch.changes):
        await sync_employees(db, client)  # someone new: learn them first, or their first check-in is lost
        st = await _sync_state(db, "attendance")
    affected = await apply_changes(db, batch.changes)
    st.cursor, st.last_ok_at, st.last_error, st.consecutive_failures = batch.cursor, utcnow(), None, 0
    await resolve_alerts(db, "crm.sync_failed")
    await _after_apply(db, affected)
    # Every poll also checks every laptop: a state that went wrong (a worker stopped between saving an event and
    # telling the laptop) is put right within one poll instead of at the person's next punch.
    with_laptop = await db.scalars(select(Device.employee_id).where(Device.revoked_at.is_(None)).distinct())
    await refresh_device_states(db, set(with_laptop.all()) - {None})
    return True


async def crm_is_healthy(db: AsyncSession) -> bool:
    st = await db.get(CrmSyncState, "attendance")
    return st is None or (st.consecutive_failures or 0) < ALERT_AFTER_FAILURES


async def refresh_employee(db: AsyncSession, client: CrmClient, employee: Employee, start: datetime, end: datetime) -> bool:
    """Fresh poll for one employee (used right before a lock decision). Ends the caller's transaction first: no
    database connection (or row lock) is held while waiting up to crm_timeout_seconds for the CRM."""
    crm_id = employee.crm_employee_id
    await db.commit()
    changes = await fetch_employee_changes(client, crm_id, start, end)
    if changes is None:
        return False
    await apply_employee_changes(db, changes)
    return True


async def fetch_employee_changes(
    client: CrmClient, crm_employee_id: str, start: datetime, end: datetime
) -> list[AttendanceChange] | None:
    """The CRM's events for one person; None if it can't be reached. Never touches the database."""
    try:
        return list(await client.attendance_for(crm_employee_id, start, end))
    except CrmError as e:
        log.warning("CRM refresh for %s failed: %s", crm_employee_id, e)
        return None


async def apply_employee_changes(db: AsyncSession, changes: list[AttendanceChange]) -> None:
    affected = await apply_changes(db, changes)
    await _after_apply(db, affected)


async def sync_employees(db: AsyncSession, client: CrmClient) -> int:
    try:
        people = await client.employees()
    except CrmError as e:
        log.warning("Employee sync failed: %s", e)
        return 0
    return await apply_employees(db, people)


async def apply_employees(db: AsyncSession, people: list[CrmEmployee]) -> int:
    """Create or update these people (a full list from the poll, or just the changed ones from a CRM push).
    People not in the list are left as they are."""
    by_crm: dict[str, Employee] = {e.crm_employee_id: e for e in (await db.scalars(select(Employee))).all()}
    now = utcnow()
    for p in people:
        emp = by_crm.get(p.employee_id)
        if emp is None:
            emp = Employee(crm_employee_id=p.employee_id, name=p.name)
            db.add(emp)
            by_crm[p.employee_id] = emp
        emp.name, emp.email, emp.department, emp.status = p.name, p.email, p.department, p.status
    await db.flush()
    for p in people:
        emp = by_crm[p.employee_id]
        emp.manager_id = by_crm[p.manager_id].id if p.manager_id in by_crm else None
        emp.backup_approver_id = by_crm[p.backup_approver_id].id if p.backup_approver_id in by_crm else None
    revoked: list[Device] = []
    for p in people:
        if p.status == REVOKING_STATUS:  # left: as if removed on the dashboard (locks released, alerts closed)
            emp = by_crm[p.employee_id]
            gone = select(Device).where(Device.employee_id == emp.id, Device.revoked_at.is_(None)).order_by(Device.id)
            for dev in (await db.scalars(gone)).all():
                await revoke_device(db, dev, "system", via="crm_exited", now=now, commit=False)
                revoked.append(dev)
    st = await _sync_state(db, "employees")
    st.last_ok_at = now
    await db.commit()
    for dev in revoked:
        await notify_revoked(dev)
    # Their check-ins that came before we knew them (stored, not applied): applied now, in order.
    affected = await apply_pending_events(db, (p.employee_id for p in people))
    if affected:
        await _after_apply(db, affected)
    return len(people)
