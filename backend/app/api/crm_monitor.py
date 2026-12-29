"""More endpoints for the CRM's Employee Monitoring pages: one person's day, screenshots, team reports, laptops.

Reading needs the CRM's key (`X-Api-Key`); the CRM checks who may see whom. Screenshots and everything that changes
something also need `X-Actor`: a person linked to an active owner / HR / IT account here, and are written to the audit log.
"""

import logging
import uuid
from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import common
from app.api.deps import DB, FULL_ACCESS, client_ip, crm_actor, require_crm
from app.api.schemas import AdminLockIn, EnrollTokenIn, EnrollTokenOut, OpenEnrollTokenOut, ResolveIn
from app.core.db import utcnow
from app.core.runtime_config import get_runtime_config
from app.core.security import hash_token, new_token
from app.core.settings import get_settings
from app.models import (
    ActivityEvent,
    AdminUser,
    Alert,
    DailySummary,
    Device,
    Employee,
    EnrollToken,
    LockEvent,
    Screenshot,
    UnlockRequest,
)
from app.services.admin_lock import lock_device, unlock_device
from app.services.alerts import audit
from app.services.devices import RestoreError, restore_device, revoke_device
from app.services.lock_engine import LockError
from app.services.open_items import day_items
from app.services.reports import build_daily_summary, day_bounds
from app.services.screenshots import read_screenshot

router = APIRouter(prefix="/api/crm", tags=["crm"], dependencies=[Depends(require_crm)])

log = logging.getLogger(__name__)

MAX_SPANS = 5000  # one person's day; a security limit
SUMS = (
    "worked_min",
    "active_min",
    "idle_min",
    "productive_min",
    "neutral_min",
    "unproductive_min",
    "unaccounted_min",
    "lock_count",
    "meeting_min",
)


async def full_actor(actor: Employee | None = Depends(crm_actor), db: AsyncSession = DB) -> AdminUser:
    """The linked owner / HR / IT account of the person in X-Actor."""
    admin = None
    if actor is not None and actor.status == "active":
        admin = await db.scalar(
            select(AdminUser).where(
                AdminUser.employee_id == actor.id, AdminUser.active.is_(True), AdminUser.role.in_(FULL_ACCESS)
            )
        )
    if admin is None:
        raise HTTPException(403, "needs a linked monitoring account (owner, HR or IT)")
    return admin


Full = Depends(full_actor)


async def _device_ids(db: AsyncSession, emp: Employee) -> list[int]:
    return list((await db.scalars(select(Device.id).where(Device.employee_id == emp.id))).all()) or [-1]


def _bounds(emp: Employee, day: date) -> tuple[datetime, datetime]:
    return day_bounds(day, get_runtime_config().effective(emp.department, emp.crm_employee_id).tz)


@router.get("/person-day")
async def person_day(employee_id: str, date_: date = Query(alias="date"), db: AsyncSession = DB):
    """One person's day: live state, numbers, activity, locks and alerts. `kept` says how far back each kind goes."""
    emp = await common.employee_by_crm_id(db, employee_id)
    start, end = _bounds(emp, date_)
    ids = await _device_ids(db, emp)
    spans = (
        await db.scalars(
            select(ActivityEvent)
            .where(
                ActivityEvent.device_id.in_(ids),
                ActivityEvent.started_at >= start - common.LONGEST_SPAN,
                ActivityEvent.started_at < end,
                ActivityEvent.ended_at > start,
            )
            .order_by(ActivityEvent.started_at.desc())
            .limit(MAX_SPANS)
        )
    ).all()
    locks = (
        await db.execute(
            select(LockEvent, UnlockRequest)
            .outerjoin(UnlockRequest, UnlockRequest.lock_event_id == LockEvent.id)
            .where(LockEvent.device_id.in_(ids), LockEvent.closed_at >= start, LockEvent.closed_at < end)
            .order_by(LockEvent.closed_at, UnlockRequest.id)
        )
    ).all()
    alerts = (
        await db.scalars(
            select(Alert)
            .where(Alert.employee_id == emp.id, Alert.created_at >= start, Alert.created_at < end)
            .order_by(Alert.created_at)
        )
    ).all()
    live = await common.live_status(db, {emp.id})
    tz_today = utcnow().astimezone(get_runtime_config().config.tz).date()
    row = await db.get(DailySummary, (emp.id, date_.isoformat()))
    person = live[0] if live else {"devices": [], "status": None}
    if not person["devices"] and spans:  # their laptop was removed, or they left: what it recorded still counts
        person = {"devices": spans, "status": None}
    if common.day_is_stale(row, person, date_, tz_today, utcnow()):
        row = await build_daily_summary(db, emp, date_)
    retention = get_runtime_config().config.retention
    return {
        "employee_id": emp.crm_employee_id,
        "date": date_.isoformat(),
        "live": live[0] if live else None,
        "day": common.summary_dict(row, emp) if row else None,
        "kept": {"activity_days": retention.activity_days, "screenshots_days": retention.screenshots_days},
        "cut": len(spans) == MAX_SPANS,
        "spans": [
            {
                "source": e.source,
                "started_at": max(e.started_at, start),
                "ended_at": min(e.ended_at, end),
                "app_name": e.app_name,
                "domain": e.domain,
                "is_idle": e.is_idle,
                "category": e.category,
            }
            for e in reversed(spans)
        ],
        "locks": [
            {
                "id": le.id,
                "closed_at": le.closed_at,
                "reopened_at": le.reopened_at,
                "working_gap_min": float(le.working_gap_min),
                "status": le.status,
                "kind": le.kind,
                "message": le.message,
                "reason": r.reason_code if r else None,
                "reason_text": r.reason_text if r else None,
                "decision": r.decision if r else None,
                "comment": r.comment if r else None,
                "decided_at": r.decided_at if r else None,
            }
            for le, r in {le.id: (le, r) for le, r in locks}.values()  # asked again after a "no": the last request counts
        ],
        "alerts": [{"id": a.id, "type": a.type, "created_at": a.created_at, "resolved_at": a.resolved_at} for a in alerts],
    }


@router.get("/open-items")
async def open_items(
    request: Request,
    employee_id: str,
    date_: date = Query(alias="date"),
    kind: Literal["window", "tab", "program"] | None = None,
    q: str | None = Query(default=None, max_length=200),
    system: bool = False,
    admin: AdminUser = Full,
    db: AsyncSession = DB,
):
    emp = await common.employee_by_crm_id(db, employee_id)
    start, end = _bounds(emp, date_)
    found = await day_items(db, await _device_ids(db, emp), start, end, kind, q, system)
    audit(
        db,
        f"admin:{admin.id}",
        "view_open_items",
        f"employee:{emp.crm_employee_id}",
        ip=client_ip(request),
        data={"date": date_.isoformat(), "via": "crm"},
    )
    await db.commit()
    kept = get_runtime_config().config.retention.open_items_days
    return {"employee_id": emp.crm_employee_id, "date": date_.isoformat(), "kept_days": kept, **found}


@router.get("/screenshots")
async def screenshots(
    request: Request, employee_id: str, date_: date = Query(alias="date"), admin: AdminUser = Full, db: AsyncSession = DB
):
    emp = await common.employee_by_crm_id(db, employee_id)
    start, end = _bounds(emp, date_)
    shots = (
        await db.scalars(
            select(Screenshot)
            .where(Screenshot.device_id.in_(await _device_ids(db, emp)), Screenshot.taken_at >= start, Screenshot.taken_at < end)
            .order_by(Screenshot.taken_at, Screenshot.monitor)
        )
    ).all()
    audit(
        db,
        f"admin:{admin.id}",
        "view_screenshots",
        f"employee:{emp.crm_employee_id}",
        ip=client_ip(request),
        data={"date": date_.isoformat(), "count": len(shots), "via": "crm"},
    )
    await db.commit()
    return {
        "screenshots": [
            {"id": str(s.id), "taken_at": s.taken_at, "monitor_count": s.monitor_count, "monitor": s.monitor} for s in shots
        ]
    }


@router.get("/screenshots/{shot_id}/{kind}")
async def screenshot_image(shot_id: uuid.UUID, kind: str, employee_id: str, _: AdminUser = Full, db: AsyncSession = DB):
    """The picture itself. employee_id must be its owner: the CRM checked that person, not the picture."""
    emp = await common.employee_by_crm_id(db, employee_id)
    shot = await db.get(Screenshot, shot_id)
    if kind not in ("thumb", "full") or shot is None or shot.device_id not in await _device_ids(db, emp):
        raise HTTPException(404, "not found")
    try:
        data = read_screenshot(shot, thumb=kind == "thumb")
    except FileNotFoundError as e:
        raise HTTPException(404, "not found") from e
    return Response(data, media_type="image/webp", headers={"Cache-Control": "private, no-store"})


@router.get("/reports/team")
async def report_team(from_: date = Query(alias="from"), to: date = Query(...), db: AsyncSession = DB):
    """Everyone's totals for a range, from the saved daily numbers (one query: never rebuilt here)."""
    if to < from_ or (to - from_).days > 92:
        raise HTTPException(422, "range must be 0-92 days")
    q = (
        select(Employee.crm_employee_id, *(func.sum(getattr(DailySummary, k)) for k in SUMS), func.count())
        .join(Employee, Employee.id == DailySummary.employee_id)
        .where(DailySummary.date >= from_.isoformat(), DailySummary.date <= to.isoformat(), DailySummary.worked_min > 0)
        .group_by(Employee.crm_employee_id)
    )
    people = []
    for crm_id, *sums, days in (await db.execute(q)).all():
        t = {k: int(v or 0) for k, v in zip(SUMS, sums, strict=True)}
        known = t["productive_min"] + t["neutral_min"] + t["unproductive_min"]
        pct = round(t["productive_min"] / known * 100, 2) if known else None
        people.append({"employee_id": crm_id, "days": days, **t, "productive_pct": pct})
    return {"from": from_.isoformat(), "to": to.isoformat(), "people": people}


@router.get("/devices")
async def devices(db: AsyncSession = DB):
    rows = (
        await db.execute(
            select(Device, Employee).join(Employee, Employee.id == Device.employee_id).order_by(Employee.name, Device.id)
        )
    ).all()
    waiting = select(LockEvent.device_id, UnlockRequest).join(LockEvent).where(UnlockRequest.decision.is_(None))
    asked = {device_id: r for device_id, r in await db.execute(waiting)}
    now = utcnow()
    rc = get_runtime_config()
    out = []
    for d, e in rows:
        offline = timedelta(minutes=rc.effective(e.department, e.crm_employee_id).alerts.offline_after_min)
        out.append(
            {
                "id": d.id,
                "employee_id": e.crm_employee_id,
                "name": e.name,
                "hostname": d.hostname,
                "state": d.state,
                "online": d.revoked_at is None and d.last_seen_at is not None and now - d.last_seen_at < offline,
                "agent_version": d.agent_version,
                "last_seen_at": d.last_seen_at,
                "last_screenshot_at": d.last_screenshot_at,
                "enrolled_at": d.enrolled_at,
                "revoked_at": d.revoked_at,
                # Waiting for an answer: Unlock approves it, so the admin must see it first
                "unlock_request": {"reason_code": asked[d.id].reason_code, "reason_text": asked[d.id].reason_text}
                if d.id in asked
                else None,
            }
        )
    return {"devices": out, "screenshot_interval_min": rc.config.tracking.screenshot_interval_min}


@router.post("/devices/{device_id}/revoke")
async def revoke(device_id: int, request: Request, admin: AdminUser = Full, db: AsyncSession = DB):
    d = await db.get(Device, device_id)
    if d is None:
        raise HTTPException(404, "laptop not found")
    await revoke_device(db, d, f"admin:{admin.id}", ip=client_ip(request), via="crm")
    return {"ok": True}


@router.post("/devices/{device_id}/restore")
async def restore(device_id: int, request: Request, admin: AdminUser = Full, db: AsyncSession = DB):
    """Take a removal back, without installing anything on the laptop."""
    d = await db.get(Device, device_id)
    if d is None:
        raise HTTPException(404, "laptop not found")
    try:
        await restore_device(db, d, f"admin:{admin.id}", ip=client_ip(request), via="crm")
    except RestoreError as e:
        raise HTTPException(409, str(e)) from e
    return {"ok": True, "state": d.state}


@router.post("/devices/{device_id}/lock")
async def lock(device_id: int, body: AdminLockIn, request: Request, admin: AdminUser = Full, db: AsyncSession = DB):
    try:
        le = await lock_device(db, device_id, admin, body.message, ip=client_ip(request), via="crm")
    except LockError as e:
        raise HTTPException(e.status_code, str(e)) from e
    return {"ok": True, "lock_event_id": le.id}


@router.post("/devices/{device_id}/unlock")
async def unlock(device_id: int, request: Request, admin: AdminUser = Full, db: AsyncSession = DB):
    try:
        device, approved = await unlock_device(db, device_id, admin, ip=client_ip(request), via="crm")
    except LockError as e:
        raise HTTPException(e.status_code, str(e)) from e
    return {"ok": True, "state": device.state, "approved_requests": approved}


@router.post("/enroll-tokens", response_model=EnrollTokenOut)
async def enroll_token(body: EnrollTokenIn, request: Request, admin: AdminUser = Full, db: AsyncSession = DB):
    emp = await common.employee_by_crm_id(db, body.crm_employee_id)
    if emp.status != "active":
        raise HTTPException(409, "this person is not active")
    token = new_token(18)
    expires = None if body.valid_hours is None else utcnow() + timedelta(hours=body.valid_hours)
    db.add(EnrollToken(token_hash=hash_token(token), employee_id=emp.id, created_by=admin.id, expires_at=expires))
    audit(
        db,
        f"admin:{admin.id}",
        "create_enroll_token",
        f"employee:{emp.crm_employee_id}",
        ip=client_ip(request),
        data={"via": "crm", "valid_hours": body.valid_hours},
    )
    await db.commit()
    url = get_settings().public_url
    return {
        "enroll_token": token,
        "crm_employee_id": emp.crm_employee_id,
        "expires_at": expires,
        "install_command": f'powershell -ExecutionPolicy Bypass -File install.ps1 -ServerUrl "{url}" -EnrollToken "{token}"',
    }


@router.get("/enroll-tokens", response_model=list[OpenEnrollTokenOut])
async def open_enroll_tokens(admin: AdminUser = Full, db: AsyncSession = DB):
    """Links not used yet and not expired, newest first, so an admin can cancel one that was shared by mistake."""
    now = utcnow()
    rows = (
        await db.execute(
            select(EnrollToken, Employee.crm_employee_id)
            .join(Employee, Employee.id == EnrollToken.employee_id)
            .where(
                EnrollToken.used_at.is_(None),
                (EnrollToken.expires_at.is_(None)) | (EnrollToken.expires_at > now),
            )
            .order_by(EnrollToken.created_at.desc(), EnrollToken.id.desc())
            .limit(500)
        )
    ).all()
    return [{"id": t.id, "crm_employee_id": crm_id, "created_at": t.created_at, "expires_at": t.expires_at} for t, crm_id in rows]


@router.post("/enroll-tokens/{token_id}/cancel")
async def cancel_enroll_token(token_id: int, request: Request, admin: AdminUser = Full, db: AsyncSession = DB):
    """An unused link stops working at once: it is marked expired now (kept for the record)."""
    t = await db.get(EnrollToken, token_id, with_for_update=True)
    now = utcnow()
    if t is None or t.used_at is not None or (t.expires_at is not None and t.expires_at <= now):
        raise HTTPException(404, "no open link with this id")
    t.expires_at = now
    emp = await db.get(Employee, t.employee_id)
    audit(
        db,
        f"admin:{admin.id}",
        "cancel_enroll_token",
        f"employee:{emp.crm_employee_id if emp else t.employee_id}",
        ip=client_ip(request),
        data={"via": "crm", "token_id": t.id},
    )
    await db.commit()
    return {"ok": True}


@router.post("/alerts/{alert_id}/resolve")
async def resolve(alert_id: int, body: ResolveIn, request: Request, admin: AdminUser = Full, db: AsyncSession = DB):
    a = await db.get(Alert, alert_id, with_for_update=True)
    if a is None:
        raise HTTPException(404, "alert not found")
    if a.type in ("lock.requested", "lock.escalated"):
        raise HTTPException(409, "decide the unlock request instead")
    if a.resolved_at is None:
        a.resolved_at = utcnow()
        a.data = {**(a.data or {}), "resolved_by": admin.id, "note": body.note}
        audit(db, f"admin:{admin.id}", "resolve_alert", f"alert:{a.id}", ip=client_ip(request), data={"via": "crm"})
        await db.commit()
    return {"ok": True}
