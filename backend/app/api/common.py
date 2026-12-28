"""Read helpers shared by the CRM API and the admin API."""

from datetime import date, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.db import utcnow
from app.core.runtime_config import get_runtime_config
from app.core.text import has_bad_chars
from app.models import ActivityEvent, Alert, DailySummary, Device, DeviceState, Employee, LockEvent, UnlockRequest
from app.services.reports import build_daily_summary, summary_dict


async def employee_by_crm_id(db: AsyncSession, crm_id: str) -> Employee:
    if has_bad_chars(crm_id):  # a NUL or half an emoji: asking Postgres would be a 500. The id isn't repeated back.
        raise HTTPException(404, "employee not found")
    emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == crm_id))
    if emp is None:
        raise HTTPException(404, f"employee {crm_id} not found")
    return emp


async def live_status(db: AsyncSession, employee_ids: set[int] | None) -> list[dict[str, Any]]:
    q = select(Employee).where(Employee.status == "active").options(selectinload(Employee.devices)).order_by(Employee.name)
    if employee_ids is not None:
        q = q.where(Employee.id.in_(employee_ids or {-1}))
    rc = get_runtime_config()
    now = utcnow()
    out = []
    for emp in (await db.scalars(q)).all():
        cfg = rc.effective(emp.department, emp.crm_employee_id)
        devices = []
        for d in emp.devices:
            if d.revoked_at is not None:
                continue
            online = d.last_seen_at is not None and now - d.last_seen_at < timedelta(minutes=cfg.alerts.offline_after_min)
            devices.append(
                {
                    "device_id": d.id,
                    "hostname": d.hostname,
                    "state": d.state,
                    "online": online,
                    "last_seen_at": d.last_seen_at,
                    "last_screenshot_at": d.last_screenshot_at,
                    "agent_version": d.agent_version,
                }
            )
        out.append(
            {
                "employee_id": emp.crm_employee_id,
                "name": emp.name,
                "department": emp.department,
                "status": devices[0]["state"] if devices else "NO_DEVICE",
                "online": any(d["online"] for d in devices),
                "devices": devices,
            }
        )
    return out


USING_MAX_AGE = timedelta(minutes=5)  # activity older than this is not "now"
LONGEST_SPAN = timedelta(hours=12)  # ingest cuts longer ones: bounds the search, so the (device, started_at) index is used
SUMMARY_MAX_AGE = timedelta(minutes=2)  # numbers of one person are built at most this often while they can still change
YESTERDAY_MAX_AGE = timedelta(minutes=30)  # a laptop may upload late what it recorded offline


async def _using_now(db: AsyncSession, device_ids: list[int], browsers: set[str]) -> dict[int, tuple[datetime, str]]:
    """{device: (when, the app or site in front right now)}. The newest app span decides: idle = nothing, a browser =
    its site when the extension reports one (the two are sampled on their own clocks), anything else = the app."""
    since = utcnow() - USING_MAX_AGE
    q = select(ActivityEvent).where(
        ActivityEvent.device_id.in_(device_ids or [-1]),
        ActivityEvent.started_at >= since - LONGEST_SPAN,
        ActivityEvent.ended_at >= since,
    )
    app: dict[int, ActivityEvent] = {}
    web: dict[int, ActivityEvent] = {}
    for e in (await db.scalars(q)).all():
        newest = web if e.source == "web" else app
        if e.source == "web" and (e.is_idle or not e.domain):
            continue
        if e.device_id not in newest or e.ended_at > newest[e.device_id].ended_at:
            newest[e.device_id] = e
    out = {}
    for d in {*app, *web}:
        a, w = app.get(d), web.get(d)
        if a is not None and a.is_idle:
            continue
        in_browser = a is None or (a.app_name or "").lower() in browsers
        name = w.domain if w is not None and in_browser else a.app_name if a is not None else None
        if name:
            out[d] = (max(x.ended_at for x in (a, w) if x is not None), name)
    return out


def day_is_stale(row: DailySummary | None, person: dict[str, Any], day: date, today: date, now: datetime) -> bool:
    """Must this person's numbers be built again? Only today's and yesterday's can still change."""
    if not person["devices"]:
        return False
    age = now - row.updated_at if row else None
    if day == today:
        # Off duty, nothing new comes in: the 15-minute job's numbers are enough
        return age is None or (age > SUMMARY_MAX_AGE and person["status"] != DeviceState.OFF_DUTY)
    return day == today - timedelta(days=1) and (age is None or age > YESTERDAY_MAX_AGE)


async def team_day(db: AsyncSession, day: date) -> list[dict[str, Any]]:
    """Everyone's live state and their numbers for one day, in one call (the CRM's team page). Numbers that can still
    change are built again when too old; an older day is read as saved (its raw data may be gone by now)."""
    people = await live_status(db, None)
    now = utcnow()
    cfg = get_runtime_config()
    today = now.astimezone(cfg.config.tz).date()
    by_crm = {e.crm_employee_id: e for e in (await db.scalars(select(Employee).where(Employee.status == "active"))).all()}
    rows = {r.employee_id: r for r in (await db.scalars(select(DailySummary).where(DailySummary.date == day.isoformat()))).all()}
    working = [d["device_id"] for p in people for d in p["devices"] if d["state"] == DeviceState.WORKING]
    browsers = {b.lower() for b in cfg.config.tracking.browser_processes}
    using = await _using_now(db, working, browsers) if day == today else {}
    out = []
    for p in people:
        emp = by_crm.get(p["employee_id"])
        if emp is None:  # left between the two reads
            continue
        row = rows.get(emp.id)
        if day_is_stale(row, p, day, today, now):
            row = await build_daily_summary(db, emp, day)
        now_using = max((using[d["device_id"]] for d in p["devices"] if d["device_id"] in using), default=None)
        out.append({**p, "using": now_using[1] if now_using else None, "day": summary_dict(row, emp) if row else None})
    return out


async def alerts_since(db: AsyncSession, since: datetime | None, employee_ids: set[int] | None, open_only: bool) -> list[dict]:
    q = select(Alert).order_by(Alert.created_at.desc()).limit(500)
    if since:  # also the ones cleared since: the CRM then clears their bells even if a push was lost
        q = q.where(or_(Alert.created_at >= since, Alert.resolved_at >= since))
    if open_only:
        q = q.where(Alert.resolved_at.is_(None))
    if employee_ids is not None:
        q = q.where(Alert.employee_id.in_(employee_ids or {-1}))
    out = []
    for a in (await db.scalars(q)).all():
        emp = await db.get(Employee, a.employee_id) if a.employee_id else None
        out.append(
            {
                "id": a.id,
                "type": a.type,
                "created_at": a.created_at,
                "resolved_at": a.resolved_at,
                "employee_id": emp.crm_employee_id if emp else None,
                "name": emp.name if emp else None,
                "device_id": a.device_id,
                "data": a.data or {},
            }
        )
    return out


async def unlock_requests(
    db: AsyncSession,
    status: str,
    employee_ids: set[int] | None,
    approver_id: int | None = None,
    decided_since: datetime | None = None,
) -> list[dict]:
    q = select(UnlockRequest).order_by(UnlockRequest.requested_at.desc()).limit(500)
    if decided_since is not None:
        q = q.where(UnlockRequest.decided_at >= decided_since)
    if employee_ids is not None:
        q = (
            q.join(LockEvent, LockEvent.id == UnlockRequest.lock_event_id)
            .join(Device, Device.id == LockEvent.device_id)
            .where(Device.employee_id.in_(employee_ids or {-1}))
        )
    if status == "pending":
        q = q.where(UnlockRequest.decision.is_(None))
    elif status in ("approved", "rejected"):
        q = q.where(UnlockRequest.decision == status)
    if approver_id is not None:
        q = q.where(UnlockRequest.approver_id == approver_id)
    out = []
    for r in (await db.scalars(q)).all():
        le = await db.get(LockEvent, r.lock_event_id)
        dev = await db.get(Device, le.device_id)
        emp = await db.get(Employee, dev.employee_id)
        if employee_ids is not None and emp.id not in employee_ids:
            continue
        out.append(
            {
                "id": r.id,
                "lock_event_id": le.id,
                "employee_id": emp.crm_employee_id,
                "name": emp.name,
                "department": emp.department,
                "hostname": dev.hostname,
                "closed_at": le.closed_at,
                "reopened_at": le.reopened_at,
                "working_gap_min": float(le.working_gap_min),
                "kind": le.kind,
                "message": le.message,
                "reason_code": r.reason_code,
                "reason_text": r.reason_text,
                "requested_at": r.requested_at,
                "escalated": r.escalated_at is not None,
                "decision": r.decision,
                "decided_at": r.decided_at,
                "comment": r.comment,
            }
        )
    return out


async def daily_report(db: AsyncSession, emp: Employee, day: date, rebuild: bool = True) -> dict:
    rc = get_runtime_config().config
    if day <= datetime.now(rc.tz).date() - timedelta(days=rc.retention.activity_days):
        rebuild = False  # its activity is (partly) deleted: building it again would save an empty day over the real one
    row = await build_daily_summary(db, emp, day) if rebuild else await db.get(DailySummary, (emp.id, day.isoformat()))
    if row is None:
        row = await build_daily_summary(db, emp, day)
    return summary_dict(row, emp)


async def range_report(db: AsyncSession, emp: Employee, start: date, end: date) -> dict:
    if end < start or (end - start).days > 92:
        raise HTTPException(422, "range must be 0-92 days")
    today = datetime.now(get_runtime_config().config.tz).date()
    days = []
    d = start
    while d <= end:
        days.append(await daily_report(db, emp, d, rebuild=d >= today - timedelta(days=1)))
        d += timedelta(days=1)
    keys = (
        "worked_min",
        "active_min",
        "idle_min",
        "productive_min",
        "neutral_min",
        "unproductive_min",
        "unaccounted_min",
        "lock_count",
        "screenshot_count",
        "meeting_min",
    )
    totals = {k: sum(x[k] for x in days) for k in keys}
    cat = totals["productive_min"] + totals["neutral_min"] + totals["unproductive_min"]
    totals["productive_pct"] = round(totals["productive_min"] / cat * 100, 2) if cat else None
    return {
        "employee_id": emp.crm_employee_id,
        "name": emp.name,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "totals": totals,
        "days": days,
    }
