"""Dashboard endpoints (`Authorization: Bearer <jwt>`)."""

import uuid
from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import AwareDatetime
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api import common
from app.api.deps import DB, FULL_ACCESS, client_ip, ensure_can_see, get_admin, require_roles, visible_employee_ids
from app.api.schemas import ConfigIn, DecisionIn, EnrollTokenIn, EnrollTokenOut, LoginIn, ResolveIn, TokenOut
from app.core.db import utcnow
from app.core.runtime_config import ConfigError, get_runtime_config, parse_config_text
from app.core.security import create_jwt, hash_token, new_token, sign_path, verify_password, verify_signed
from app.core.settings import get_settings
from app.models import (
    ActivityEvent,
    AdminUser,
    Alert,
    AuditLog,
    Device,
    Employee,
    EnrollToken,
    LockEvent,
    Role,
    Screenshot,
)
from app.services.alerts import audit
from app.services.devices import revoke_device as revoke_device_
from app.services.lock_engine import LockError, decide
from app.services.open_items import day_items
from app.services.reports import day_bounds
from app.services.screenshots import read_screenshot

router = APIRouter(prefix="/api/admin", tags=["admin"])
files_router = APIRouter(prefix="/api/files", tags=["files"])

Admin = Depends(get_admin)
FullAdmin = Depends(require_roles(*FULL_ACCESS))
ConfigAdmin = Depends(require_roles(Role.OWNER, Role.IT))


# ---- auth --------------------------------------------------------------------
@router.post("/auth/login", response_model=TokenOut)
async def login(body: LoginIn, request: Request, db: AsyncSession = DB):
    admin = await db.scalar(select(AdminUser).where(AdminUser.email == body.email.lower().strip()))
    if admin is None or not admin.active or not verify_password(body.password, admin.password_hash):
        raise HTTPException(401, "wrong email or password")
    audit(db, f"admin:{admin.id}", "login", ip=client_ip(request))
    await db.commit()
    return {
        "access_token": create_jwt({"sub": str(admin.id), "typ": "admin", "role": admin.role}),
        "role": admin.role,
        "name": admin.name,
    }


@router.get("/me")
async def me(admin: AdminUser = Admin):
    return {"id": admin.id, "email": admin.email, "name": admin.name, "role": admin.role, "employee_id": admin.employee_id}


# ---- people & devices ----------------------------------------------------------
@router.get("/employees")
async def employees(admin: AdminUser = Admin, db: AsyncSession = DB):
    ids = await visible_employee_ids(db, admin)
    q = select(Employee).options(selectinload(Employee.devices)).order_by(Employee.name)
    if ids is not None:
        q = q.where(Employee.id.in_(ids or {-1}))
    return {
        "employees": [
            {
                "id": e.id,
                "employee_id": e.crm_employee_id,
                "name": e.name,
                "email": e.email,
                "department": e.department,
                "status": e.status,
                "devices": [
                    {"id": d.id, "hostname": d.hostname, "state": d.state, "revoked": d.revoked_at is not None} for d in e.devices
                ],
            }
            for e in (await db.scalars(q)).all()
        ]
    }


@router.get("/live-status")
async def live_status(admin: AdminUser = Admin, db: AsyncSession = DB):
    return {"employees": await common.live_status(db, await visible_employee_ids(db, admin))}


@router.get("/devices")
async def devices(admin: AdminUser = FullAdmin, db: AsyncSession = DB):
    rows = (await db.scalars(select(Device).order_by(Device.id))).all()
    return {
        "devices": [
            {
                "id": d.id,
                "employee_id": d.employee_id,
                "hostname": d.hostname,
                "state": d.state,
                "agent_version": d.agent_version,
                "last_seen_at": d.last_seen_at,
                "enrolled_at": d.enrolled_at,
                "revoked_at": d.revoked_at,
            }
            for d in rows
        ]
    }


@router.post("/devices/{device_id}/revoke")
async def revoke_device(device_id: int, request: Request, admin: AdminUser = FullAdmin, db: AsyncSession = DB):
    d = await db.get(Device, device_id)
    if d is None:
        raise HTTPException(404, "device not found")
    await revoke_device_(db, d, f"admin:{admin.id}", ip=client_ip(request))
    return {"ok": True}


@router.post("/enroll-tokens", response_model=EnrollTokenOut)
async def create_enroll_token(body: EnrollTokenIn, request: Request, admin: AdminUser = FullAdmin, db: AsyncSession = DB):
    emp = await common.employee_by_crm_id(db, body.crm_employee_id)
    token = new_token(18)
    expires = None if body.valid_hours is None else utcnow() + timedelta(hours=body.valid_hours)
    db.add(EnrollToken(token_hash=hash_token(token), employee_id=emp.id, created_by=admin.id, expires_at=expires))
    audit(db, f"admin:{admin.id}", "create_enroll_token", f"employee:{emp.crm_employee_id}", ip=client_ip(request))
    await db.commit()
    url = get_settings().public_url
    return {
        "enroll_token": token,
        "crm_employee_id": emp.crm_employee_id,
        "expires_at": expires,
        "install_command": (f'powershell -ExecutionPolicy Bypass -File install.ps1 -ServerUrl "{url}" -EnrollToken "{token}"'),
    }


# ---- activity & screenshots ------------------------------------------------------
async def _employee_day(db: AsyncSession, admin: AdminUser, crm_id: str, day: date):
    emp = await common.employee_by_crm_id(db, crm_id)
    await ensure_can_see(db, admin, emp.id)
    cfg = get_runtime_config().effective(emp.department, emp.crm_employee_id)
    start, end = day_bounds(day, cfg.tz)
    device_ids = list((await db.scalars(select(Device.id).where(Device.employee_id == emp.id))).all()) or [-1]
    return emp, start, end, device_ids


@router.get("/timeline")
async def timeline(employee_id: str, date_: date = Query(alias="date"), admin: AdminUser = Admin, db: AsyncSession = DB):
    emp, start, end, device_ids = await _employee_day(db, admin, employee_id, date_)
    events = (
        await db.scalars(
            select(ActivityEvent)
            .where(ActivityEvent.device_id.in_(device_ids), ActivityEvent.started_at < end, ActivityEvent.ended_at > start)
            .order_by(ActivityEvent.started_at)
        )
    ).all()
    locks = (
        await db.scalars(
            select(LockEvent).where(LockEvent.device_id.in_(device_ids), LockEvent.closed_at >= start, LockEvent.closed_at < end)
        )
    ).all()
    return {
        "employee_id": emp.crm_employee_id,
        "date": date_.isoformat(),
        "events": [
            {
                "source": e.source,
                "started_at": e.started_at,
                "ended_at": e.ended_at,
                "app_name": e.app_name,
                "window_title": e.window_title,
                "domain": e.domain,
                "url": e.url,
                "is_idle": e.is_idle,
                "category": e.category,
            }
            for e in events
        ],
        "locks": [
            {
                "id": le.id,
                "closed_at": le.closed_at,
                "reopened_at": le.reopened_at,
                "working_gap_min": float(le.working_gap_min),
                "status": le.status,
            }
            for le in locks
        ],
    }


@router.get("/open-items")
async def open_items(
    request: Request,
    employee_id: str,
    date_: date = Query(alias="date"),
    kind: Literal["window", "tab", "program"] | None = None,
    q: str | None = Query(default=None, max_length=200),
    system: bool = False,
    admin: AdminUser = FullAdmin,
    db: AsyncSession = DB,
):
    emp, start, end, device_ids = await _employee_day(db, admin, employee_id, date_)
    found = await day_items(db, device_ids, start, end, kind, q, system)
    audit(
        db,
        f"admin:{admin.id}",
        "view_open_items",
        f"employee:{emp.crm_employee_id}",
        ip=client_ip(request),
        data={"date": date_.isoformat()},
    )
    await db.commit()
    return {"employee_id": emp.crm_employee_id, "date": date_.isoformat(), **found}


@router.get("/screenshots")
async def screenshots(
    request: Request, employee_id: str, date_: date = Query(alias="date"), admin: AdminUser = FullAdmin, db: AsyncSession = DB
):
    emp, start, end, device_ids = await _employee_day(db, admin, employee_id, date_)
    shots = (
        await db.scalars(
            select(Screenshot)
            .where(Screenshot.device_id.in_(device_ids), Screenshot.taken_at >= start, Screenshot.taken_at < end)
            .order_by(Screenshot.taken_at, Screenshot.monitor)
        )
    ).all()
    audit(
        db,
        f"admin:{admin.id}",
        "view_screenshots",
        f"employee:{emp.crm_employee_id}",
        ip=client_ip(request),
        data={"date": date_.isoformat(), "count": len(shots)},
    )
    await db.commit()
    return {
        "employee_id": emp.crm_employee_id,
        "date": date_.isoformat(),
        "screenshots": [
            {
                "id": str(s.id),
                "taken_at": s.taken_at,
                "monitor_count": s.monitor_count,
                "monitor": s.monitor,
                "size_kb": s.size_kb,
                "thumb_url": sign_path(f"/api/files/screenshots/{s.id}/thumb"),
                "full_url": sign_path(f"/api/files/screenshots/{s.id}/full"),
            }
            for s in shots
        ],
    }


@files_router.get("/screenshots/{shot_id}/{kind}")
async def screenshot_file(shot_id: uuid.UUID, kind: str, exp: int, sig: str, db: AsyncSession = DB):
    if kind not in ("thumb", "full") or not verify_signed(f"/api/files/screenshots/{shot_id}/{kind}", exp, sig):
        raise HTTPException(403, "invalid or expired link")
    shot = await db.get(Screenshot, shot_id)
    if shot is None:
        raise HTTPException(404, "not found")
    return Response(
        read_screenshot(shot, thumb=kind == "thumb"), media_type="image/webp", headers={"Cache-Control": "private, max-age=300"}
    )


# ---- reports -----------------------------------------------------------------
@router.get("/reports/daily")
async def report_daily(employee_id: str, date_: date = Query(alias="date"), admin: AdminUser = Admin, db: AsyncSession = DB):
    emp = await common.employee_by_crm_id(db, employee_id)
    await ensure_can_see(db, admin, emp.id)
    return await common.daily_report(db, emp, date_)


@router.get("/reports/range")
async def report_range(
    employee_id: str, from_: date = Query(alias="from"), to: date = Query(...), admin: AdminUser = Admin, db: AsyncSession = DB
):
    emp = await common.employee_by_crm_id(db, employee_id)
    await ensure_can_see(db, admin, emp.id)
    return await common.range_report(db, emp, from_, to)


# ---- locks & alerts ------------------------------------------------------------
@router.get("/unlock-requests")
async def list_unlock_requests(status: str = "pending", admin: AdminUser = Admin, db: AsyncSession = DB):
    return {"requests": await common.unlock_requests(db, status, await visible_employee_ids(db, admin))}


@router.post("/unlock-requests/{request_id}/decision")
async def decide_unlock(request_id: int, body: DecisionIn, request: Request, admin: AdminUser = Admin, db: AsyncSession = DB):
    try:
        req = await decide(db, request_id, body.decision == "approved", admin=admin, comment=body.comment, ip=client_ip(request))
    except LockError as e:
        raise HTTPException(e.status_code, str(e)) from e
    return {"id": req.id, "decision": req.decision, "decided_at": req.decided_at}


@router.get("/alerts")
async def alerts(since: AwareDatetime | None = None, open_only: bool = True, admin: AdminUser = Admin, db: AsyncSession = DB):
    return {"alerts": await common.alerts_since(db, since, await visible_employee_ids(db, admin), open_only)}


@router.post("/alerts/{alert_id}/resolve")
async def resolve_alert(alert_id: int, body: ResolveIn, admin: AdminUser = FullAdmin, db: AsyncSession = DB):
    a = await db.get(Alert, alert_id)
    if a is None:
        raise HTTPException(404, "alert not found")
    a.resolved_at = utcnow()
    a.data = {**(a.data or {}), "resolved_by": admin.id, "note": body.note}
    await db.commit()
    return {"ok": True}


# ---- central config (config/monitoring.yaml) --------------------------------------
@router.get("/config")
async def get_config(admin: AdminUser = ConfigAdmin):
    rc = get_runtime_config()
    err = rc.last_error
    return {
        "version": rc.version,
        "path": str(rc.path),
        "yaml": rc.text,
        "error": {"message": str(err), "details": err.details} if err else None,
    }


@router.post("/config/validate")
async def validate_config(body: ConfigIn, admin: AdminUser = ConfigAdmin):
    try:
        parse_config_text(body.yaml)
    except ConfigError as e:
        return {"valid": False, "message": str(e), "details": e.details}
    return {"valid": True}


@router.put("/config")
async def put_config(body: ConfigIn, request: Request, admin: AdminUser = ConfigAdmin, db: AsyncSession = DB):
    rc = get_runtime_config()
    old = rc.version
    try:
        await rc.save_and_notify(body.yaml)
    except ConfigError as e:
        raise HTTPException(422, {"message": str(e), "details": e.details}) from e
    audit(db, f"admin:{admin.id}", "update_config", ip=client_ip(request), data={"from": old, "to": rc.version})
    await db.commit()
    return {"version": rc.version}


@router.get("/config/effective")
async def effective_config(employee_id: str, admin: AdminUser = ConfigAdmin, db: AsyncSession = DB):
    emp = await common.employee_by_crm_id(db, employee_id)
    cfg = get_runtime_config().effective(emp.department, emp.crm_employee_id)
    return {
        "employee_id": emp.crm_employee_id,
        "department": emp.department,
        "config": cfg.model_dump(exclude={"overrides"}),
        "agent_payload": cfg.agent_payload(),
    }


# ---- audit -------------------------------------------------------------------
@router.get("/audit-log")
async def audit_log(
    limit: int = Query(200, le=2000), admin: AdminUser = Depends(require_roles(Role.OWNER, Role.HR)), db: AsyncSession = DB
):
    rows = (await db.scalars(select(AuditLog).order_by(AuditLog.at.desc()).limit(limit))).all()
    return {
        "entries": [
            {"at": r.at, "actor": r.actor, "action": r.action, "target": r.target, "ip": r.ip, "data": r.data} for r in rows
        ]
    }
