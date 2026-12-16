"""Endpoints called by the company CRM (`X-Api-Key`; decisions also send `X-Actor: <CRM employee id>`)."""

from datetime import date

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import AwareDatetime
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import common
from app.api.deps import DB, client_ip, crm_actor, require_crm
from app.api.schemas import DecisionIn
from app.core.security import create_jwt
from app.core.settings import get_settings
from app.models import AdminUser, Employee
from app.services.crm_client import CrmError, get_crm_client, parse_change, parse_employee
from app.services.crm_sync import apply_employees, apply_pushed, poll_attendance
from app.services.lock_engine import LockError, decide

router = APIRouter(prefix="/api/crm", tags=["crm"], dependencies=[Depends(require_crm)])


@router.get("/live-status")
async def live_status(db: AsyncSession = DB):
    return {"employees": await common.live_status(db, None)}


@router.get("/team-day")
async def team_day(date_: date = Query(alias="date"), db: AsyncSession = DB):
    return {"date": date_.isoformat(), "people": await common.team_day(db, date_)}


@router.get("/alerts")
async def alerts(since: AwareDatetime | None = None, open_only: bool = False, db: AsyncSession = DB):
    return {"alerts": await common.alerts_since(db, since, None, open_only)}


@router.get("/reports/daily")
async def report_daily(employee_id: str, date_: date = Query(alias="date"), db: AsyncSession = DB):
    emp = await common.employee_by_crm_id(db, employee_id)
    return await common.daily_report(db, emp, date_)


@router.get("/reports/range")
async def report_range(employee_id: str, from_: date = Query(alias="from"), to: date = Query(...), db: AsyncSession = DB):
    emp = await common.employee_by_crm_id(db, employee_id)
    return await common.range_report(db, emp, from_, to)


@router.get("/unlock-requests")
async def list_unlock_requests(
    status: str = "pending", manager_id: str | None = None, since: AwareDatetime | None = None, db: AsyncSession = DB
):
    """since: only requests decided at or after it (the CRM's meetings job asks for the last week, not all of them)."""
    approver = None
    if manager_id:
        approver = (await common.employee_by_crm_id(db, manager_id)).id
    return {"requests": await common.unlock_requests(db, status, None, approver, since)}


@router.post("/unlock-requests/{request_id}/decision")
async def decide_unlock(
    request_id: int,
    body: DecisionIn,
    request: Request,
    actor: Employee | None = Depends(crm_actor),
    db: AsyncSession = DB,
):
    if actor is None:
        raise HTTPException(400, "X-Actor header with the deciding employee's CRM id is required")
    try:
        req = await decide(
            db, request_id, body.decision == "approved", crm_actor=actor, comment=body.comment, ip=client_ip(request)
        )
    except LockError as e:
        raise HTTPException(e.status_code, str(e)) from e
    return {"id": req.id, "decision": req.decision, "decided_at": req.decided_at}


MAX_PUSH_ITEMS = 500  # one CRM save writes a handful; a security limit, not a tunable


def _items(body: dict, key: str) -> list[dict]:
    items = body.get(key)
    if not isinstance(items, list) or len(items) > MAX_PUSH_ITEMS:
        raise HTTPException(422, f"`{key}` must be a list of at most {MAX_PUSH_ITEMS} items")
    return items


@router.post("/attendance/push")
async def push_attendance(body: dict, db: AsyncSession = DB):
    """The CRM sends attendance events the moment it saves them (no polling delay). The 30 s poll stays as a
    safety net: an event that arrives both ways is applied once (crm_events)."""
    try:
        changes = [parse_change(c) for c in _items(body, "changes")]
    except (KeyError, TypeError, ValueError, CrmError) as e:
        raise HTTPException(422, f"bad change: {e}") from e
    return {"applied": await apply_pushed(db, get_crm_client(), changes)}


@router.post("/employees/push")
async def push_employees(body: dict, db: AsyncSession = DB):
    """The CRM sends the people it just changed (approved, disabled, new manager): no 15-minute wait."""
    try:
        people = [parse_employee(e) for e in _items(body, "employees")]
    except (KeyError, TypeError, ValueError) as e:
        raise HTTPException(422, f"bad employee: {e}") from e
    return {"synced": await apply_employees(db, people)}


@router.post("/attendance/sync-now")
async def sync_now(db: AsyncSession = DB):
    ok = await poll_attendance(db, get_crm_client())
    if not ok:
        raise HTTPException(502, "CRM poll failed")
    return {"ok": True}


# SSO is opened in the browser (no API key header), so it is on its own router.
sso_router = APIRouter(prefix="/api/crm", tags=["crm"])
SSO_MAX_LIFETIME_SECONDS = 300


@sso_router.get("/sso")
async def sso(token: str, db: AsyncSession = DB):
    """CRM signs {sub: <CRM employee id>, iat, exp} with CRM_SSO_SECRET (HS256, exp - iat <= 5 min)."""
    s = get_settings()
    try:
        claims = jwt.decode(token, s.crm_sso_secret, algorithms=["HS256"], options={"require": ["exp", "iat", "sub"]})
    except jwt.PyJWTError as e:
        raise HTTPException(401, "invalid SSO token") from e
    if claims["exp"] - claims["iat"] > SSO_MAX_LIFETIME_SECONDS:
        raise HTTPException(401, "SSO token lifetime too long (max 5 minutes)")
    emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == str(claims.get("sub"))))
    admin = await db.scalar(select(AdminUser).where(AdminUser.employee_id == emp.id, AdminUser.active.is_(True))) if emp else None
    if admin is None:
        raise HTTPException(403, "no dashboard access for this CRM user")
    access = create_jwt({"sub": str(admin.id), "typ": "admin", "role": admin.role})
    return RedirectResponse(f"{s.public_url.rstrip('/')}/#/sso?token={access}", status_code=302)
