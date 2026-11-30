"""Tell the CRM the moment something it shows has changed (no waiting for the CRM to ask).

What is pushed, after the transaction that saved it commits:
- a new alert (lock.requested, lock.escalated, agent.tampered, ...): the CRM rings the right people's bell;
- an alert that was cleared (`resolved_at` set): open CRM pages drop it, no bell;
- a laptop's state changing (WORKING, BREAK, LOCKED, OFF_DUTY): CRM pages showing live status reload;
- an unlock request created or decided: the CRM's approvals list reloads.

POST {CRM_BASE_URL}/api/monitoring/push with X-Api-Key = CRM_API_KEY (the same key and private network as the
attendance poll). The push is built in its own session after the commit, so it holds only committed rows.
A failed push is logged and never fails our own work: the CRM also catches up on alerts by itself.
Works in both processes (API and scheduler): the listeners are on the Session class.
"""

from __future__ import annotations

import asyncio
import logging

import httpx
from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session

from app.core import db as dbmod
from app.core.settings import get_settings
from app.models import Alert, Device, Employee, LockEvent, UnlockRequest

log = logging.getLogger(__name__)

PUSH_TIMEOUT_SECONDS = 3.0
_KEY = "crm_push"  # session.info[_KEY] = {"alerts": set(ids), "devices": set(ids), "unlocks": set(ids)}
_tasks: set[asyncio.Task] = set()  # running pushes (a task nobody holds can be garbage-collected mid-way)
_client: httpx.AsyncClient | None = None
_transport: httpx.AsyncBaseTransport | None = None  # tests put a fake CRM here


def configured() -> bool:
    s = get_settings()
    return s.crm_mode == "api" and bool(s.crm_base_url and s.crm_api_key) or _transport is not None


def _http() -> httpx.AsyncClient:
    """One client per process: its connection stays open, so a push doesn't pay for a new one."""
    global _client
    if _client is None:
        s = get_settings()
        _client = httpx.AsyncClient(base_url=(s.crm_base_url or "http://crm").rstrip("/"),
                                    headers={"X-Api-Key": s.crm_api_key}, transport=_transport)
    return _client


def set_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    """Tests: send pushes to a fake CRM (None = back to normal)."""
    global _transport, _client
    _transport, _client = transport, None


def _note(session: Session, kind: str, obj_id: int) -> None:
    session.info.setdefault(_KEY, {"alerts": set(), "devices": set(), "unlocks": set()})[kind].add(obj_id)


@event.listens_for(Session, "after_flush")
def _collect(session: Session, _ctx) -> None:
    for obj in list(session.new) + list(session.dirty):
        if isinstance(obj, Alert) and (obj in session.new or inspect(obj).attrs.resolved_at.history.has_changes()):
            _note(session, "alerts", obj.id)
        elif isinstance(obj, Device) and (obj in session.new or inspect(obj).attrs.state.history.has_changes()):
            _note(session, "devices", obj.id)
        elif isinstance(obj, UnlockRequest) and (obj in session.new
                                                  or inspect(obj).attrs.decision.history.has_changes()
                                                  or inspect(obj).attrs.approver_id.history.has_changes()):
            _note(session, "unlocks", obj.id)


@event.listens_for(Session, "after_commit")
def _after_commit(session: Session) -> None:
    pending = session.info.pop(_KEY, None)
    if not pending or not configured():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # a CLI command without an event loop: the CRM catches up by itself
        return
    task = loop.create_task(push(pending))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


@event.listens_for(Session, "after_rollback")
def _forget(session: Session) -> None:
    session.info.pop(_KEY, None)


async def _crm_id(db, employee_id: int | None) -> str | None:
    if employee_id is None:
        return None
    return await db.scalar(select(Employee.crm_employee_id).where(Employee.id == employee_id))


async def build(db, pending: dict) -> dict:
    body: dict = {"alerts": [], "devices": [], "unlock_requests": []}
    for a in (await db.scalars(select(Alert).where(Alert.id.in_(pending["alerts"] or {-1})))).all():
        emp = await db.get(Employee, a.employee_id) if a.employee_id else None
        body["alerts"].append({"id": a.id, "type": a.type, "created_at": a.created_at.isoformat(),
                               "resolved_at": a.resolved_at.isoformat() if a.resolved_at else None,
                               "employee_id": emp.crm_employee_id if emp else None,
                               "name": emp.name if emp else None, "data": a.data or {}})
    for d in (await db.scalars(select(Device).where(Device.id.in_(pending["devices"] or {-1})))).all():
        body["devices"].append({"device_id": d.id, "employee_id": await _crm_id(db, d.employee_id), "state": d.state})
    for r in (await db.scalars(select(UnlockRequest).where(UnlockRequest.id.in_(pending["unlocks"] or {-1})))).all():
        le = await db.get(LockEvent, r.lock_event_id)
        dev = await db.get(Device, le.device_id) if le else None
        body["unlock_requests"].append({"id": r.id, "employee_id": await _crm_id(db, dev.employee_id if dev else None),
                                        "decision": r.decision})
    return body


async def push(pending: dict) -> None:
    """Never raises: a failed push is logged."""
    try:
        async with dbmod.session_factory()() as db:
            body = await build(db, pending)
        if not any(body.values()):
            return
        r = await _http().post("/api/monitoring/push", json=body, timeout=PUSH_TIMEOUT_SECONDS)
        if r.status_code >= 400:
            log.warning("crm.push_refused status=%s", r.status_code)
    except Exception:
        log.exception("crm.push_failed")


async def wait_for_pushes() -> None:
    """Tests: wait until every push started so far has finished."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)
