"""Daily summaries per employee (office day in the configured timezone)."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import upsert_insert, utcnow
from app.core.runtime_config import get_runtime_config
from app.models import ActivityEvent, DailySummary, Device, Employee, LockEvent, LockStatus, Screenshot, UnlockRequest
from app.services.attendance import meeting_intervals, minutes_in, working_intervals


def day_bounds(day: date, tz) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=tz).astimezone(UTC)
    return start, start + timedelta(days=1)


def _mins(seconds: float) -> int:
    return int(round(seconds / 60))


async def build_daily_summary(db: AsyncSession, employee: Employee, day: date) -> DailySummary:
    cfg = get_runtime_config().effective(employee.department, employee.crm_employee_id)
    start, end = day_bounds(day, cfg.tz)
    upto = min(end, utcnow())
    worked = minutes_in(await working_intervals(db, employee, start, upto)) if upto > start else 0.0
    # Meetings are paused (nothing tracked) but are work: productive, and part of the worked time.
    meeting = minutes_in(await meeting_intervals(db, employee, start, upto)) if upto > start else 0.0

    device_ids = [d for d in (await db.scalars(select(Device.id).where(Device.employee_id == employee.id))).all()]
    events = []
    if device_ids:
        events = (
            await db.scalars(
                select(ActivityEvent).where(
                    ActivityEvent.device_id.in_(device_ids), ActivityEvent.started_at < end, ActivityEvent.ended_at > start
                )
            )
        ).all()

    browsers = {b.lower() for b in cfg.tracking.browser_processes}
    has_web = any(e.source == "web" for e in events)
    idle = active = 0.0
    by_cat: dict[str, float] = defaultdict(float)
    apps: dict[str, float] = defaultdict(float)
    sites: dict[str, float] = defaultdict(float)
    for e in events:
        secs = (min(e.ended_at, end) - max(e.started_at, start)).total_seconds()
        if secs <= 0:
            continue
        if e.source == "app":
            if e.is_idle:
                idle += secs
                continue
            active += secs
            if e.app_name:
                apps[e.app_name] += secs
            # Browser time is categorised from web events when the extension reports them.
            if not (has_web and (e.app_name or "").lower() in browsers):
                by_cat[e.category or cfg.categories.default] += secs
        elif e.source == "web" and not e.is_idle:
            if e.domain:
                sites[e.domain] += secs
            by_cat[e.category or cfg.categories.default] += secs

    locks = []
    as_meeting: set[int] = set()
    shots = 0
    if device_ids:
        locks = (
            await db.scalars(
                select(LockEvent).where(
                    LockEvent.device_id.in_(device_ids), LockEvent.closed_at >= start, LockEvent.closed_at < end
                )
            )
        ).all()
        # A lock approved as a meeting or client visit: that time was a meeting, not unaccounted.
        approved_ids = [le.id for le in locks if le.status == LockStatus.APPROVED]
        if approved_ids and cfg.attendance.meeting_unlock_reasons:
            q = select(UnlockRequest.lock_event_id).where(
                UnlockRequest.lock_event_id.in_(approved_ids),
                UnlockRequest.decision == "approved",
                UnlockRequest.reason_code.in_(cfg.attendance.meeting_unlock_reasons),
            )
            as_meeting = set((await db.scalars(q)).all())
        shots = (
            await db.scalar(
                select(func.count(Screenshot.taken_at.distinct()))
                .select_from(Screenshot)
                .where(Screenshot.device_id.in_(device_ids), Screenshot.taken_at >= start, Screenshot.taken_at < end)
            )
            or 0
        )
    lock_meeting = sum(float(le.working_gap_min) for le in locks if le.id in as_meeting)
    by_cat["productive"] += (meeting + lock_meeting) * 60
    categorised = sum(by_cat.values())

    # Pictures of an earlier day may be deleted already (by the retention of that time, not today's): the number stays.
    if end < utcnow() - timedelta(days=1):
        saved = await db.get(DailySummary, (employee.id, day.isoformat()))
        shots = max(shots, saved.screenshot_count) if saved is not None else shots

    def top(d: dict[str, float]) -> list[dict[str, Any]]:
        return [{"name": k, "minutes": _mins(v)} for k, v in sorted(d.items(), key=lambda kv: -kv[1])[:5]]

    values = {
        "worked_min": int(round(worked + meeting)),
        "active_min": _mins(active),
        "idle_min": _mins(idle),
        "productive_min": _mins(by_cat["productive"]),
        "unproductive_min": _mins(by_cat["unproductive"]),
        "neutral_min": _mins(by_cat["neutral"]),
        "productive_pct": round(by_cat["productive"] / categorised * 100, 2) if categorised else None,
        "unaccounted_min": int(round(sum(float(le.working_gap_min) for le in locks if le.id not in as_meeting))),
        "meeting_min": int(round(meeting + lock_meeting)),
        "lock_count": sum(1 for le in locks if le.status != LockStatus.RECORDED),
        "screenshot_count": int(shots),
        "top_apps": top(apps),
        "top_sites": top(sites),
        "updated_at": utcnow(),
    }
    key = day.isoformat()
    # Two requests may build the same day at once (dashboard + CRM + nightly job): one atomic upsert.
    insert = upsert_insert(db)
    stmt = insert(DailySummary).values(employee_id=employee.id, date=key, **values)
    await db.execute(stmt.on_conflict_do_update(index_elements=["employee_id", "date"], set_=values))
    await db.commit()
    return await db.get(DailySummary, (employee.id, key), populate_existing=True)


def summary_dict(row: DailySummary, employee: Employee) -> dict[str, Any]:
    return {
        "employee_id": employee.crm_employee_id,
        "name": employee.name,
        "department": employee.department,
        "date": row.date,
        "worked_min": row.worked_min,
        "active_min": row.active_min,
        "idle_min": row.idle_min,
        "productive_min": row.productive_min,
        "neutral_min": row.neutral_min,
        "unproductive_min": row.unproductive_min,
        "productive_pct": float(row.productive_pct) if row.productive_pct is not None else None,
        "unaccounted_min": row.unaccounted_min,
        "lock_count": row.lock_count,
        "meeting_min": row.meeting_min or 0,
        "screenshot_count": row.screenshot_count,
        "top_apps": row.top_apps or [],
        "top_sites": row.top_sites or [],
    }


async def today_in_tz() -> date:
    return datetime.now(get_runtime_config().config.tz).date()
