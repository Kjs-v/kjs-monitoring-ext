"""Endpoints called by the Windows agent (`Authorization: Device <token>`)."""

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import DB, get_device
from app.api.schemas import (
    AgentStateOut,
    EventsIn,
    HeartbeatIn,
    HeartbeatOut,
    LockEventIn,
    LockEventOut,
    OpenItemsIn,
    RegisterIn,
    RegisterOut,
    UnlockRequestIn,
    UnlockRequestOut,
)
from app.core.db import utcnow
from app.core.runtime_config import get_runtime_config
from app.core.security import hash_token, new_token
from app.core.settings import get_settings
from app.models import Device, DeviceState, Employee, EnrollToken, LockEvent, LockStatus
from app.services.activity import IncomingEvent, ingest_events
from app.services.attendance import attendance_state
from app.services.crm_client import get_crm_client
from app.services.lock_engine import (
    OPEN_STATUSES,
    LockError,
    check_daily_idle,
    evaluate_gap,
    lock_text,
    request_unlock,
)
from app.services.open_items import IncomingItem, ingest_open_items
from app.services.screenshots import ScreenshotRejected, store_screenshot

router = APIRouter(prefix="/api/agent", tags=["agent"])


async def agent_state(db: AsyncSession, device: Device) -> dict:
    emp = await db.get(Employee, device.employee_id)
    assert emp is not None
    rc = get_runtime_config()
    cfg = rc.effective(emp.department, emp.crm_employee_id)
    lock = None
    if device.state == DeviceState.LOCKED:
        lock = await db.scalar(
            select(LockEvent)
            .where(LockEvent.device_id == device.id, LockEvent.status.in_(OPEN_STATUSES))
            .order_by(LockEvent.id.desc())
            .limit(1)
        )
    return {
        "device_id": device.id,
        "state": device.state,
        "lock_event_id": lock.id if lock else None,
        "lock_status": lock.status if lock else None,
        # The lock screen's text when the server (not this laptop) started the lock; None = the laptop's own text.
        "lock_message": lock_text(lock, cfg),
        "config": cfg.agent_payload(),
        "config_version": rc.version,
        "server_time": utcnow(),
    }


@router.post("/register", response_model=RegisterOut)
async def register(body: RegisterIn, db: AsyncSession = DB):
    et = await db.scalar(select(EnrollToken).where(EnrollToken.token_hash == hash_token(body.enroll_token)))
    now = utcnow()
    if et is None or et.used_at is not None or (et.expires_at is not None and et.expires_at < now):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid, used or expired enrollment token")
    emp = await db.get(Employee, et.employee_id)
    if emp is None or emp.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "employee is not active")
    # Burn the token atomically first: two simultaneous registrations cannot both succeed.
    burned = await db.execute(
        update(EnrollToken).where(EnrollToken.id == et.id, EnrollToken.used_at.is_(None)).values(used_at=now)
    )
    if burned.rowcount != 1:
        await db.rollback()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid, used or expired enrollment token")
    token = new_token()
    device = Device(
        employee_id=emp.id,
        hostname=body.hostname,
        agent_version=body.agent_version,
        device_token_hash=hash_token(token),
        last_seen_at=now,
    )
    db.add(device)
    await db.flush()
    et.device_id = device.id
    device.state = await attendance_state(db, emp, now)
    await db.commit()
    return {**(await agent_state(db, device)), "device_token": token}


@router.get("/state", response_model=AgentStateOut)
async def get_state(device: Device = Depends(get_device), db: AsyncSession = DB):
    return await agent_state(db, device)


@router.post("/heartbeat", response_model=HeartbeatOut)
async def heartbeat(body: HeartbeatIn, device: Device = Depends(get_device), db: AsyncSession = DB):
    device.last_seen_at = utcnow()
    device.tray_alive = body.tray_alive
    if body.agent_version:
        device.agent_version = body.agent_version
    await db.commit()
    return {"server_time": utcnow(), "state": device.state, "config_version": get_runtime_config().version}


@router.post("/events")
async def post_events(body: EventsIn, device: Device = Depends(get_device), db: AsyncSession = DB):
    stored = await ingest_events(db, device, [IncomingEvent(**e.model_dump()) for e in body.events])
    if stored and any(e.is_idle for e in body.events):
        await check_daily_idle(db, device)  # idle added up over the day; locks through the WebSocket and /state
    return {"received": len(body.events), "stored": stored}


@router.post("/open-items")
async def post_open_items(body: OpenItemsIn, device: Device = Depends(get_device), db: AsyncSession = DB):
    stored = await ingest_open_items(db, device, [IncomingItem(**i.model_dump()) for i in body.items])
    return {"received": len(body.items), "stored": stored}


@router.post("/screenshots")
async def post_screenshot(
    taken_at: datetime = Form(...),
    monitor_count: int = Form(1),
    monitor: int | None = Form(None, ge=1, le=16),
    file: UploadFile = File(...),
    device: Device = Depends(get_device),
    db: AsyncSession = DB,
):
    if taken_at.tzinfo is None:
        raise HTTPException(422, "taken_at must include a timezone offset")
    if taken_at > utcnow() + timedelta(minutes=5):
        raise HTTPException(422, "taken_at is in the future (check the laptop clock)")
    limit = get_settings().max_screenshot_bytes
    data = await file.read(limit + 1)  # never buffer more than the limit
    if len(data) > limit:
        raise HTTPException(413, "file too large")
    try:
        shot = await store_screenshot(db, device, taken_at, monitor_count, data, monitor)
    except ScreenshotRejected as e:
        raise HTTPException(422, str(e)) from e
    if shot is None:
        return {"stored": False, "reason": "outside_working_time"}
    return {"stored": True, "id": str(shot.id)}


@router.post("/lock-events", response_model=LockEventOut)
async def post_lock_event(body: LockEventIn, device: Device = Depends(get_device), db: AsyncSession = DB):
    try:
        d = await evaluate_gap(db, get_crm_client(), device, body.closed_at, body.reopened_at, body.kind)
    except LockError as e:
        raise HTTPException(e.status_code, str(e)) from e
    out = {"action": d.action, "lock_event_id": d.lock_event_id, "working_gap_min": d.working_gap_min, "reason": d.reason}
    if d.action == "lock":
        emp = await db.get(Employee, device.employee_id)
        cfg = get_runtime_config().effective(emp.department, emp.crm_employee_id)
        payload = cfg.agent_payload()["lock"]
        # Already locked by an admin or the daily idle rule: that lock's text, not the one for this report
        own = lock_text(await db.get(LockEvent, d.lock_event_id), cfg)
        out["message"] = own or payload["idle_message" if body.kind == "idle" else "message"]
        out["reasons"] = cfg.lock.reasons
    return out


@router.post("/unlock-requests", response_model=UnlockRequestOut)
async def post_unlock_request(body: UnlockRequestIn, device: Device = Depends(get_device), db: AsyncSession = DB):
    try:
        req = await request_unlock(db, device, body.lock_event_id, body.reason_code, body.reason_text)
    except LockError as e:
        raise HTTPException(e.status_code, str(e)) from e
    return {"unlock_request_id": req.id, "lock_event_id": req.lock_event_id, "status": LockStatus.PENDING}
